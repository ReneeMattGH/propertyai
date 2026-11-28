import sys
import os
import time
import json
from pathlib import Path
import psutil

user_site = Path(r"C:\Users\Mackenzie Campbel\AppData\Roaming\Python\Python311\site-packages")
reconstruction_dir = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction")
repo_root = Path(r"d:\Mac\project\WorldSmith")

for p in [user_site, reconstruction_dir, repo_root]:
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import torch
from huggingface_hub import hf_hub_download, snapshot_download

def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)

def main():
    log("=== PHASE 3: GENUINE QWEN LOCAL INFERENCE ===")
    model_id = "Qwen/Qwen2-VL-2B-Instruct"
    test_image_path = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\plans\plan_01_creston_villa_12x9.png")
    output_json = Path(r"d:\Mac\project\WorldSmith\propertyai\floor_plan_reconstruction\benchmark\qwen_inference_evidence.json")

    assert test_image_path.exists(), f"Test image not found: {test_image_path}"

    process = psutil.Process(os.getpid())
    ram_initial_mb = process.memory_info().rss / (1024 * 1024)
    log(f"Initial process RAM: {ram_initial_mb:.1f} MB")

    # Download model files
    log(f"Downloading/verifying weights for {model_id}...")
    dl_start = time.perf_counter()
    model_dir = snapshot_download(
        repo_id=model_id,
        allow_patterns=["*.json", "*.safetensors", "*.txt"],
        resume_download=True,
    )
    dl_time = time.perf_counter() - dl_start
    log(f"Model files ready in {dl_time:.2f}s at: {model_dir}")

    # Inspect downloaded files
    total_size_mb = sum(f.stat().st_size for f in Path(model_dir).glob("**/*") if f.is_file()) / (1024 * 1024)
    log(f"Total model weights on disk: {total_size_mb:.2f} MB ({total_size_mb/1024:.2f} GB)")

    # Load processor and model
    from transformers import Qwen2VLForConditionalGeneration, AutoProcessor
    from qwen_vl_utils import process_vision_info
    from PIL import Image

    log("Loading AutoProcessor...")
    processor = AutoProcessor.from_pretrained(model_dir)

    log("Loading Qwen2VLForConditionalGeneration into memory (CPU/Float32 or BFloat16)...")
    load_start = time.perf_counter()
    model = Qwen2VLForConditionalGeneration.from_pretrained(
        model_dir,
        torch_dtype=torch.float32,
        low_cpu_mem_usage=True,
    )
    model.eval()
    load_time = time.perf_counter() - load_start
    log(f"Model loaded into memory in {load_time:.2f}s")

    ram_after_load_mb = process.memory_info().rss / (1024 * 1024)
    model_ram_mb = ram_after_load_mb - ram_initial_mb
    log(f"Process RAM after model load: {ram_after_load_mb:.1f} MB (Delta: +{model_ram_mb:.1f} MB)")

    total_params = sum(p.numel() for p in model.parameters())
    trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
    log(f"Total model parameters: {total_params:,} ({total_params/1e9:.2f}B)")

    # Run genuine local forward pass
    log(f"Running genuine local VLM inference on {test_image_path.name}...")
    pil_img = Image.open(test_image_path)
    
    prompt = (
        "You are an expert architectural analysis model. Analyze this floor plan image.\n"
        "1. Identify the drawing type.\n"
        "2. List all visible rooms and spaces with their approximate locations.\n"
        "3. Read any dimension text annotations visible on the drawing.\n"
        "Provide a concise, structured response."
    )

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "image", "image": pil_img},
                {"type": "text", "text": prompt},
            ],
        }
    ]

    prep_start = time.perf_counter()
    text = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    image_inputs, video_inputs = process_vision_info(messages)
    inputs = processor(
        text=[text],
        images=image_inputs,
        videos=video_inputs,
        padding=True,
        return_tensors="pt",
    )
    prep_time = time.perf_counter() - prep_start
    log(f"Image preprocessing and tokenization complete in {prep_time:.2f}s")

    log("Executing model.generate() [NO FALLBACK]...")
    infer_start = time.perf_counter()
    with torch.no_grad():
        generated_ids = model.generate(
            **inputs,
            max_new_tokens=256,
            do_sample=False,
        )
    infer_time = time.perf_counter() - infer_start
    log(f"Inference complete in {infer_time:.2f}s")

    generated_ids_trimmed = [
        out_ids[len(in_ids):] for in_ids, out_ids in zip(inputs.input_ids, generated_ids)
    ]
    output_text = processor.batch_decode(
        generated_ids_trimmed, skip_special_tokens=True, clean_up_tokenization_spaces=False
    )[0]

    num_tokens = len(generated_ids_trimmed[0])
    tok_per_sec = num_tokens / infer_time if infer_time > 0 else 0
    log(f"Generated {num_tokens} tokens ({tok_per_sec:.2f} tok/s)")
    log(f"\n--- MODEL OUTPUT ---\n{output_text}\n--------------------")

    evidence = {
        "status": "SUCCESS",
        "model_id": model_id,
        "local_snapshot_dir": model_dir,
        "model_size_disk_mb": round(total_size_mb, 2),
        "total_parameters": total_params,
        "trainable_parameters": trainable_params,
        "precision": "torch.float32",
        "device_used": "cpu",
        "ram_usage_mb": {
            "initial": round(ram_initial_mb, 1),
            "after_load": round(ram_after_load_mb, 1),
            "delta_model": round(model_ram_mb, 1),
        },
        "vram_usage_mb": 0.0,
        "timings_seconds": {
            "download_verification": round(dl_time, 2),
            "weights_load": round(load_time, 2),
            "preprocessing": round(prep_time, 2),
            "inference": round(infer_time, 2),
            "total_end_to_end": round(dl_time + load_time + prep_time + infer_time, 2),
        },
        "generation": {
            "new_tokens": num_tokens,
            "tokens_per_second": round(tok_per_sec, 2),
            "input_image": str(test_image_path),
            "prompt": prompt,
            "response": output_text,
        },
        "is_genuine_local_inference": True,
        "fallback_used": False,
    }

    with open(output_json, "w", encoding="utf-8") as f:
        json.dump(evidence, f, indent=2)

    log(f"Saved Qwen inference evidence to: {output_json}")

if __name__ == "__main__":
    main()
