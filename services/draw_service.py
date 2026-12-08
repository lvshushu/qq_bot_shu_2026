# -*- coding: utf-8 -*-
"""生图服务适配层（2026-10-13 起后端改为 ComfyUI）。

职责：把「已解析好的生图请求」翻译成 ComfyUI 工作流并取回图片。
    - 不含队列 / 节流（由 core/draw_queue.py 负责）
    - 不含显存调度（由 services/gpu_scheduler.py + gpu_arbiter 负责）

对外保持旧接口形状：generate(prompt, negative_prompt, **kw) -> dict
"""
import os
import random

from services.comfy_service import (ComfyService, graph_t2i, graph_i2i,
                                    graph_video, graph_video_from_image)

# 旧版 Fooocus 的 performance 档位 → 采样步数（保持配置兼容）
PERF_STEPS = {
    "Quality": 40,
    "Speed": 25,
    "Extreme Speed": 12,
    "Lightning": 8,
    "Hyper-SD": 4,
}

# 比例别名 -> (宽, 高)
RATIOS = {
    "竖": (832, 1216), "portrait": (832, 1216),
    "横": (1216, 832), "landscape": (1216, 832),
    "方": (1024, 1024), "square": (1024, 1024),
}


class DrawService:
    def __init__(self, base_url=None, output_dir=None, poll_interval=2.0):
        self.comfy = ComfyService(base_url=base_url, output_dir=output_dir,
                                  poll_interval=poll_interval)

    # ---------------- 探活 ----------------
    def health(self):
        return self.comfy.health()

    def checkpoints(self):
        return self.comfy.checkpoints()

    def has_node(self, node):
        return self.comfy.has_node(node)

    # ---------------- 生成 ----------------
    def generate(self, prompt, negative_prompt="", model=None, performance="Speed",
                 aspect_ratio="832*1216", image_number=1, seed=-1, cfg=None,
                 steps=None, sampler=None, scheduler=None, lora=None,
                 lora_strength=0.8, vae=None, lora_preset=None,
                 ref_image=None, denoise=0.6, width=None, height=None,
                 stop_flag=None, prefix="bot", mode="t2i", motion_model=None,
                 frames=16, fps=8, context_length=16, loader="checkpoint",
                 beta_schedule="autoselect", **kw):
        """文生图 / 图生图。ref_image 给绝对路径时走图生图。"""
        if width is None or height is None:
            width, height = parse_ratio(aspect_ratio)
        # ComfyUI 的 KSampler 只接受 seed >= 0；-1 表示「随机」
        seed = int(seed)
        if seed < 0:
            seed = random.randint(0, 2 ** 31 - 1)
        if steps is None:
            steps = PERFORMANCE_STEPS(performance)
        if cfg is None:
            cfg = 7.0
        if sampler is None:
            sampler = "dpmpp_2m"
        if scheduler is None:
            scheduler = "karras"
        beta = beta_schedule or "autoselect"

        if mode == "video":
            graph = graph_video(ckpt=model, motion_model=motion_model,
                                positive=prompt, negative=negative_prompt,
                                width=int(width), height=int(height),
                                steps=int(steps), cfg=float(cfg), frames=int(frames),
                                fps=int(fps), seed=int(seed), sampler=sampler,
                                scheduler=scheduler, context_length=int(context_length),
                                prefix=prefix, beta_schedule=beta,
                                lora=lora, lora_strength=float(lora_strength),
                                vae=vae)
            return self.comfy.generate(graph, stop_flag=stop_flag)

        if mode == "i2v":
            name = self.comfy.upload_image(ref_image)
            graph = graph_video_from_image(ckpt=model, image_name=name,
                                           motion_model=motion_model,
                                           positive=prompt, negative=negative_prompt,
                                           width=int(width), height=int(height),
                                           steps=int(steps), cfg=float(cfg),
                                           frames=int(frames), fps=int(fps),
                                           seed=int(seed), denoise=float(denoise),
                                           sampler=sampler,
                                           scheduler=scheduler,
                                           context_length=int(context_length),
                                           prefix=prefix, beta_schedule=beta)
            return self.comfy.generate(graph, stop_flag=stop_flag)

        if ref_image:
            name = self.comfy.upload_image(ref_image)
            graph = graph_i2i(ckpt=model, image_name=name, positive=prompt,
                              negative=negative_prompt, width=int(width),
                              height=int(height), steps=int(steps), cfg=float(cfg),
                              denoise=float(denoise), sampler=sampler,
                              scheduler=scheduler, seed=int(seed),
                              batch=int(image_number), lora=lora,
                              lora_strength=float(lora_strength), vae=vae,
                              prefix=prefix)
        else:
            graph = graph_t2i(ckpt=model, positive=prompt, negative=negative_prompt,
                              width=int(width), height=int(height), steps=int(steps),
                              cfg=float(cfg), sampler=sampler, scheduler=scheduler,
                              seed=int(seed), batch=int(image_number), lora=lora,
                              lora_strength=float(lora_strength), vae=vae,
                              prefix=prefix, loader=loader)
        return self.comfy.generate(graph, stop_flag=stop_flag)

    def generate_graph(self, graph, stop_flag=None):
        return self.comfy.generate(graph, stop_flag=stop_flag)

    def free(self):
        return self.comfy.free()


def parse_ratio(ratio):
    """支持 '832*1216' / '832x1216' / '竖' / 'portrait' / [w, h]。"""
    if isinstance(ratio, (list, tuple)) and len(ratio) == 2:
        return int(ratio[0]), int(ratio[1])
    s = str(ratio or "").strip()
    if s in RATIOS:
        return RATIOS[s]
    for sep in ("*", "x", "X", "×"):
        if sep in s:
            a, b = s.split(sep, 1)
            try:
                return int(a.strip()), int(b.strip())
            except Exception:
                break
    return RATIOS["竖"]


def PERFORMANCE_STEPS(performance):
    return PERF_STEPS.get(str(performance or "Speed"), 25)
