"""Fail-closed token-probability extraction for llama.cpp@63bef272 llama-server /completion.

Fixes the instrumentation bug in vm_train_cua_v2.py where llama-server returned `logprob` /
`top_logprobs` while the parser read `prob` / `top_probs` and silently defaulted missing values to 1.0.
Never defaults missing token probabilities to 1.0: raises ValueError when probability metadata is absent.
"""
from __future__ import annotations

import json
import math
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any


def _entry_prob(obj: dict[str, Any]) -> float:
    if "prob" in obj and obj["prob"] is not None:
        p = float(obj["prob"])
    elif "logprob" in obj and obj["logprob"] is not None:
        p = math.exp(float(obj["logprob"]))
    else:
        raise ValueError(f"Missing prob/logprob in llama-server token entry: {sorted(obj.keys())}")
    if not (0.0 <= p <= 1.0001):
        raise ValueError(f"Out-of-range probability {p!r} from entry {obj!r}")
    return min(1.0, max(0.0, p))


def parse_completion_probs(data: dict[str, Any]) -> tuple[list[float], list[float]]:
    """Extract (selected_tok_probs, top1_minus_top2_margins) from llama-server /completion JSON.

    Supports both llama.cpp >=63bef272 (`logprob` / `top_logprobs`) and legacy (`prob` / `probs` / `top_probs`).
    Fails closed if tokens were predicted but `completion_probabilities` is missing or lacks prob/logprob.
    """
    n_pred = int(data.get("tokens_predicted", 0))
    items = data.get("completion_probabilities")
    if items is None:
        if n_pred > 0:
            raise ValueError(f"Missing completion_probabilities for {n_pred} predicted tokens")
        return [], []
    if n_pred > 0 and len(items) == 0:
        raise ValueError(f"Empty completion_probabilities for {n_pred} predicted tokens")

    probs: list[float] = []
    margins: list[float] = []
    for item in items:
        top = item.get("top_logprobs")
        if top is None:
            top = item.get("top_probs")
        if top is None:
            top = item.get("probs")
        if "prob" in item or "logprob" in item:
            p_sel = _entry_prob(item)
        elif top:
            p_sel = _entry_prob(top[0])
        else:
            raise ValueError(f"Token item lacks prob/logprob and top_logprobs/probs: {sorted(item.keys())}")

        if top and len(top) >= 2:
            p0 = _entry_prob(top[0])
            p1 = _entry_prob(top[1])
            margins.append(max(0.0, p0 - p1))
        elif top and len(top) == 1:
            margins.append(_entry_prob(top[0]))
        else:
            margins.append(p_sel)
        probs.append(p_sel)
    return probs, margins


class LlamaServerClient:
    """Managed CPU-only (or ngl) llama-server client with fail-closed logprob extraction."""

    def __init__(
        self,
        llama_bin: Path,
        gguf_path: Path,
        *,
        port: int = 18082,
        threads: int = 8,
        ngl: int = 0,
        ctx: int = 1024,
        seed: int = 1729,
        log_path: Path | None = None,
    ):
        self.gguf_path = Path(gguf_path)
        self.port = port
        self.seed = seed
        self.url = f"http://127.0.0.1:{port}/completion"
        self.log_path = log_path or self.gguf_path.with_suffix(".server.log")
        self._logf = self.log_path.open("w")
        self.first_raw_prob_item: dict[str, Any] | None = None
        cmd = [
            str(Path(llama_bin) / "llama-server"),
            "-m", str(self.gguf_path),
            "--host", "127.0.0.1",
            "--port", str(port),
            "-c", str(ctx),
            "-t", str(threads),
            "-ngl", str(ngl),
            "--no-webui",
        ]
        self.proc = subprocess.Popen(cmd, stdout=self._logf, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self._logf.flush()
                raise RuntimeError(
                    f"llama-server exited rc={self.proc.returncode}: "
                    f"{self.log_path.read_text(errors='replace')[-1000:]}"
                )
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.5)
        self.close()
        raise TimeoutError(f"llama-server failed to become healthy on port {port}")

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self._logf.close()

    def __enter__(self) -> LlamaServerClient:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def complete(self, system: str, user: str, *, max_new: int = 64, cache_prompt: bool = False) -> dict[str, Any]:
        prompt = f"SYSTEM: {system}\nUSER: {user}\nASSISTANT:"
        body = {
            "prompt": prompt,
            "n_predict": max_new,
            "temperature": 0.0,
            "top_k": 1,
            "top_p": 1.0,
            "min_p": 0.0,
            "repeat_penalty": 1.0,
            "seed": self.seed,
            "cache_prompt": cache_prompt,
            "n_probs": 2,
            "stop": ["<|endoftext|>", "\n"],
        }
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
        dt = time.perf_counter() - t0
        if self.first_raw_prob_item is None and data.get("completion_probabilities"):
            self.first_raw_prob_item = data["completion_probabilities"][0]
        probs, margins = parse_completion_probs(data)
        if not probs:
            raise ValueError(f"No token probabilities returned for completion raw={data.get('content')!r}")
        return {
            "raw": (data.get("content") or "").strip(),
            "seconds": round(dt, 4),
            "prompt_tokens": int(data.get("tokens_evaluated", 0)),
            "output_tokens": int(data.get("tokens_predicted", 0)),
            "tok_probs": [round(p, 6) for p in probs],
            "tok_margins": [round(m, 6) for m in margins],
            "min_tok_prob": round(min(probs), 6),
        }
