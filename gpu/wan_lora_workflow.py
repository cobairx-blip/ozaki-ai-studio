"""Prepare a ComfyUI Wan 2.2 I2V API graph for a neutral local test.

Derived from the checked-in Comfy-Org template, with standard and LightX2V
sampling modes and separate LoRA nodes on both experts. Adapters must be
chosen for compatibility with each expert and sampling mode.
This module only builds data. It does not connect to ComfyUI, read model files,
download weights, submit jobs, or prove that any model or LoRA has loaded.
"""
import argparse
import json
import math
import re


def _filename(value, suffix):
    # ComfyUI chooses a file inside an already-configured model/input folder.
    # Keep this deliberately narrower than arbitrary ComfyUI relative paths.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_. -]{1,180}", value):
        raise ValueError("Expected a simple filename without folders")
    if value.startswith(".") or not value.lower().endswith(suffix):
        raise ValueError("Unexpected file extension")
    return value


def make_graph(*, image, high_model, low_model, high_lora, low_lora,
               text_encoder, vae, strength_high=1.0, strength_low=1.0,
               width=640, height=384, frames=33, seed=20261230, mode="standard"):
    """Return API prompt nodes, not a UI workflow and not a submitted job."""
    for value in (high_model, low_model, high_lora, low_lora, text_encoder, vae):
        _filename(value, (".safetensors",))
    _filename(image, (".png", ".jpg", ".jpeg", ".webp"))
    for size in (width, height):
        if type(size) is not int or not 256 <= size <= 1280 or size % 16:
            raise ValueError("Dimensions must be multiples of 16 between 256 and 1280")
    if type(frames) is not int or frames < 5 or frames > 81 or (frames - 1) % 4:
        raise ValueError("Frame count must be 4n+1 between 5 and 81")
    if type(seed) is not int or not 0 <= seed <= 2**64 - 1:
        raise ValueError("Invalid seed")
    for strength in (strength_high, strength_low):
        if type(strength) not in (int, float) or not math.isfinite(strength) or not 0 < strength <= 2:
            raise ValueError("LoRA strength must be positive and at most 2")
    if mode not in ("standard", "lightning"):
        raise ValueError("Mode must be standard or lightning")
    if mode == "standard" and any("lightx2v_4steps" in name.lower() for name in (high_lora, low_lora)):
        raise ValueError("LightX2V 4-step adapters require lightning mode")
    steps, split, cfg = (4, 2, 1.0) if mode == "lightning" else (20, 10, 3.5)

    def node(name, **inputs):
        return {"class_type": name, "inputs": inputs}

    # Expand the checked-in UI subgraph and use its standard sampling values.
    # The added LoRA nodes are an intentional change to that branch.
    prompt = {
        "97": node("LoadImage", image=image),
        "84": node("CLIPLoader", clip_name=text_encoder, type="wan", device="default"),
        "90": node("VAELoader", vae_name=vae),
        "95": node("UNETLoader", unet_name=high_model, weight_dtype="default"),
        "96": node("UNETLoader", unet_name=low_model, weight_dtype="default"),
        "101": node("LoraLoaderModelOnly", model=["95", 0], lora_name=high_lora,
                    strength_model=strength_high),
        "102": node("LoraLoaderModelOnly", model=["96", 0], lora_name=low_lora,
                    strength_model=strength_low),
        "104": node("ModelSamplingSD3", model=["101", 0], shift=5.0),
        "103": node("ModelSamplingSD3", model=["102", 0], shift=5.0),
        "93": node("CLIPTextEncode", clip=["84", 0], text="Gentle ocean waves roll toward a quiet beach, static camera."),
        "89": node("CLIPTextEncode", clip=["84", 0], text="blurry, low quality, text, watermark"),
        "98": node("WanImageToVideo", positive=["93", 0], negative=["89", 0],
                   vae=["90", 0], start_image=["97", 0], width=width, height=height,
                   length=frames, batch_size=1),
        "86": node("KSamplerAdvanced", model=["104", 0], add_noise="enable", noise_seed=seed,
                   steps=steps, cfg=cfg, sampler_name="euler", scheduler="simple", positive=["98", 0],
                   negative=["98", 1], latent_image=["98", 2], start_at_step=0,
                   end_at_step=split, return_with_leftover_noise="enable"),
        "85": node("KSamplerAdvanced", model=["103", 0], add_noise="disable", noise_seed=0,
                   steps=steps, cfg=cfg, sampler_name="euler", scheduler="simple", positive=["98", 0],
                   negative=["98", 1], latent_image=["86", 0], start_at_step=split,
                   end_at_step=steps, return_with_leftover_noise="disable"),
        "87": node("VAEDecode", samples=["85", 0], vae=["90", 0]),
        "94": node("CreateVideo", images=["87", 0], fps=16.0),
        "108": node("SaveVideo", video=["94", 0], filename_prefix="ozaki_neutral_test",
                    format="auto", codec="auto"),
    }
    validate_graph(prompt)
    return prompt


def validate_graph(graph):
    """Check references, type and placement of both adapters and sampler chain.

    This is an offline structure check, not ComfyUI schema or weight validation.
    """
    expected = {"95": "UNETLoader", "96": "UNETLoader", "101": "LoraLoaderModelOnly",
                "102": "LoraLoaderModelOnly", "104": "ModelSamplingSD3", "103": "ModelSamplingSD3",
                "86": "KSamplerAdvanced", "85": "KSamplerAdvanced", "98": "WanImageToVideo",
                "87": "VAEDecode", "94": "CreateVideo", "108": "SaveVideo"}
    if not isinstance(graph, dict):
        raise ValueError("Expected a graph")
    for key, cls in expected.items():
        if graph.get(key, {}).get("class_type") != cls:
            raise ValueError("Missing required node " + key)
    for key, source in (("101", "95"), ("102", "96"), ("104", "101"), ("103", "102"),
                        ("86", "104"), ("85", "103")):
        if graph[key].get("inputs", {}).get("model") != [source, 0]:
            raise ValueError("Invalid model chain " + key)
    for key, field, source, slot in (("85", "latent_image", "86", 0), ("87", "samples", "85", 0),
                                    ("94", "images", "87", 0), ("108", "video", "94", 0)):
        if graph[key].get("inputs", {}).get(field) != [source, slot]:
            raise ValueError("Invalid output chain " + key)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("image", "high-model", "low-model", "high-lora", "low-lora", "text-encoder", "vae"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--mode", choices=("standard", "lightning"), default="standard")
    args = vars(parser.parse_args())
    print(json.dumps(make_graph(**args), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
