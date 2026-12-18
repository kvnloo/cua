"""Build pinned stock HobbyLM-1B-computer-use Q8_0 GGUF via Fuel Labs' exact to_gguf_1b.py + llama-quantize."""
from __future__ import annotations

import argparse
import gc
import shutil
import subprocess
import sys
from pathlib import Path

from huggingface_hub import snapshot_download
from safetensors.torch import load_file, save_file
import torch


BASE_REPO = "harims95/hobbylm-1B-instruct"
BASE_REV = "8a90f6eb6a3d7c7eb952fd01b512a406821366ab"
ADAPTER_REPO = "Hobbylm/hobbylm-1B-computer-use"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--to-gguf", required=True)
    ap.add_argument("--llama-cpp", required=True)
    ap.add_argument("--out-gguf", required=True)
    args = ap.parse_args()

    out_gguf = Path(args.out_gguf)
    if out_gguf.exists():
        print(f"[stock_q8] already exists: {out_gguf}", flush=True)
        return

    work = Path(args.work)
    base_dir = Path(snapshot_download(BASE_REPO, revision=BASE_REV, local_dir=str(work / "base")))
    adap_dir = Path(snapshot_download(ADAPTER_REPO, local_dir=str(work / "adapter")))

    import json
    cfg = json.loads((adap_dir / "adapter_config.json").read_text())
    scale = float(cfg["lora_alpha"]) / float(cfg["r"])

    base_sd = {k: v.float() for k, v in load_file(str(base_dir / "model.safetensors")).items()}
    adap_sd = load_file(str(adap_dir / "adapter_model.safetensors"))

    a_map = {}
    for k, v in adap_sd.items():
        if ".lora_A." in k:
            pref = k.split(".lora_A.")[0]
            a_map[pref] = v.float()

    merged = 0
    for k, v in adap_sd.items():
        if ".lora_B." not in k:
            continue
        pref = k.split(".lora_B.")[0]
        wkey = pref.replace("base_model.model.", "") + ".weight"
        assert wkey in base_sd, f"Missing base weight {wkey}"
        delta = (v.float() @ a_map[pref]) * scale
        assert delta.shape == base_sd[wkey].shape
        base_sd[wkey] = (base_sd[wkey] + delta).contiguous()
        merged += 1
    assert merged > 0, "No LoRA tensors merged!"

    merged_dir = work / "merged_stock"
    merged_dir.mkdir(parents=True, exist_ok=True)
    save_file(base_sd, str(merged_dir / "model.safetensors"))
    for fn in ("config.json", "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt", "special_tokens_map.json"):
        src = base_dir / fn
        if src.exists():
            shutil.copy2(src, merged_dir / fn)
    print(f"[stock_q8] merged {merged} LoRA pairs -> {merged_dir}", flush=True)
    del base_sd, adap_sd, a_map
    gc.collect()

    f32_gguf = work / "stock-F32.gguf"
    out_gguf.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, args.to_gguf, str(merged_dir), str(f32_gguf), "--llama-cpp", args.llama_cpp], check=True)
    subprocess.run([str(Path(args.llama_cpp) / "build/bin/llama-quantize"), str(f32_gguf), str(out_gguf), "Q8_0"], check=True)
    f32_gguf.unlink(missing_ok=True)
    print(f"[stock_q8] built {out_gguf} ({out_gguf.stat().st_size / 1e6:.1f} MB)", flush=True)


if __name__ == "__main__":
    main()
