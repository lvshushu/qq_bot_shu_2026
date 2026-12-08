# -*- coding: utf-8 -*-
"""ComfyUI HTTP 客户端 + 工作流构造（2026-10-13 生图升级）。

替代原 Fooocus 客户端。职责：
    - /prompt 提交、/history 轮询、/queue 查询、/interrupt 中断、/free 释放显存
    - /upload/image 上传参考图（图生图用）
    - /object_info 读取可选模型清单（checkpoints / vae / loras / 自定义节点）
    - 工作流构造：文生图 / 图生图 / 视频（AnimateDiff）

时序语义（对应目标 5）：
    submit() 之后是**排队等待**，不是超时失败。wait() 不设时间上限，
    只在后端进程消失或任务进入 error 状态时才返回失败。
"""
import json
import os
import time
import uuid

import requests

DEFAULT_BASE = "http://127.0.0.1:8188"
# 本机 ComfyUI 输出目录；分发版默认为空，由 data/config.json 的 draw.comfy_output_dir 填写
DEFAULT_OUTPUT_DIR = os.environ.get("COMFY_OUTPUT_DIR", "")


class ComfyService:
    def __init__(self, base_url=None, output_dir=None, poll_interval=2.0,
                 http_timeout=30):
        self.base = (base_url or DEFAULT_BASE).rstrip("/")
        self.output_dir = output_dir or DEFAULT_OUTPUT_DIR
        self.poll_interval = poll_interval
        self.http_timeout = http_timeout

    # ---------------- 基础调用 ----------------
    def health(self):
        try:
            r = requests.get(self.base + "/system_stats", timeout=5)
            return r.status_code == 200
        except Exception:
            return False

    def object_info(self, node):
        r = requests.get(self.base + "/object_info/" + node, timeout=self.http_timeout)
        r.raise_for_status()
        return r.json().get(node) or {}

    def list_options(self, node, field):
        """读某个节点某个下拉框的可选值列表（如 CheckpointLoaderSimple.ckpt_name）。"""
        try:
            info = self.object_info(node)
            return list(info["input"]["required"][field][0])
        except Exception:
            return []

    def checkpoints(self):
        return self.list_options("CheckpointLoaderSimple", "ckpt_name")

    def vaes(self):
        return [v for v in self.list_options("VAELoader", "vae_name") if v != "pixel_space"]

    def loras(self):
        return self.list_options("LoraLoader", "lora_name")

    def has_node(self, node):
        try:
            return bool(self.object_info(node))
        except Exception:
            return False

    def upload_image(self, path, subfolder="", overwrite=True):
        """上传本地图片给 LoadImage 使用，返回可直接写进工作流的文件名。"""
        with open(path, "rb") as f:
            files = {"image": (os.path.basename(path), f, "image/png")}
            data = {"overwrite": "true" if overwrite else "false"}
            if subfolder:
                data["subfolder"] = subfolder
            r = requests.post(self.base + "/upload/image", files=files, data=data,
                              timeout=60)
        r.raise_for_status()
        d = r.json()
        name = d.get("name")
        sub = d.get("subfolder") or ""
        return ("%s/%s" % (sub, name)) if sub else name

    def queue_prompt(self, graph):
        payload = {"prompt": graph, "client_id": str(uuid.uuid4())}
        r = requests.post(self.base + "/prompt", json=payload, timeout=60)
        if r.status_code != 200:
            raise RuntimeError("ComfyUI /prompt %s: %s" % (r.status_code, r.text[:500]))
        return r.json().get("prompt_id")

    def history(self, prompt_id):
        r = requests.get(self.base + "/history/" + str(prompt_id),
                         timeout=self.http_timeout)
        r.raise_for_status()
        return r.json().get(str(prompt_id))

    def queue_state(self):
        try:
            r = requests.get(self.base + "/queue", timeout=10)
            d = r.json()
            return {"running": len(d.get("queue_running") or []),
                    "pending": len(d.get("queue_pending") or [])}
        except Exception:
            return {"running": None, "pending": None}

    def interrupt(self):
        try:
            requests.post(self.base + "/interrupt", timeout=10)
            return True
        except Exception:
            return False

    def free(self, unload_models=True, free_memory=True):
        try:
            r = requests.post(self.base + "/free",
                              json={"unload_models": unload_models,
                                    "free_memory": free_memory}, timeout=30)
            return r.status_code == 200
        except Exception:
            return False

    # ---------------- 结果解析 ----------------
    def _outputs_to_paths(self, outputs):
        imgs = []
        for out in (outputs or {}).values():
            for im in out.get("images", []) or []:
                sub = im.get("subfolder") or ""
                fn = im.get("filename") or ""
                if not fn:
                    continue
                imgs.append(os.path.join(self.output_dir, sub, fn) if sub
                            else os.path.join(self.output_dir, fn))
            for v in out.get("gifs", []) or []:
                sub = v.get("subfolder") or ""
                fn = v.get("filename") or ""
                if fn:
                    imgs.append(os.path.join(self.output_dir, sub, fn) if sub
                                else os.path.join(self.output_dir, fn))
        return imgs

    def wait(self, prompt_id, stop_flag=None, on_wait=None):
        """阻塞直到任务结束。返回 (status, images, error)。

        status 取值：done | error | aborted | backend_down
        没有超时上限 —— 排队等待是正常状态。
        """
        t0 = time.time()
        down_streak = 0
        while True:
            if stop_flag is not None and stop_flag.is_set():
                self.interrupt()
                return "aborted", [], None
            try:
                rec = self.history(prompt_id)
                down_streak = 0
            except Exception as e:
                down_streak += 1
                if down_streak >= 6:
                    return "backend_down", [], repr(e)
                time.sleep(self.poll_interval)
                continue
            if rec:
                st = (rec.get("status") or {}).get("status_str")
                if st == "error":
                    msgs = (rec.get("status") or {}).get("messages") or []
                    return "error", [], json.dumps(msgs, ensure_ascii=False)[:800]
                imgs = self._outputs_to_paths(rec.get("outputs") or {})
                if imgs and (rec.get("status") or {}).get("completed"):
                    return "done", imgs, None
                if not imgs and (rec.get("status") or {}).get("completed"):
                    return "error", [], (
                        "ComfyUI 已完成但没有返回图片；请检查 data/config.json 的 "
                        "draw.comfy_output_dir 是否指向 ComfyUI 的 output 目录。")
            elif on_wait is not None:
                try:
                    on_wait(round(time.time() - t0, 1))
                except Exception:
                    pass
            time.sleep(self.poll_interval)

    def generate(self, graph, stop_flag=None, on_wait=None):
        """一步到位：提交 + 等待。返回 dict{status, images, elapsed, task_id, error}。"""
        t0 = time.time()
        pid = self.queue_prompt(graph)
        st, imgs, err = self.wait(pid, stop_flag=stop_flag, on_wait=on_wait)
        return {"status": st, "images": imgs, "elapsed": round(time.time() - t0, 2),
                "task_id": pid, "error": err}


# ==========================================================================
# 工作流构造
# ==========================================================================
def graph_t2i(ckpt, positive, negative, width=832, height=1216, steps=25, cfg=7.0,
              sampler="dpmpp_2m", scheduler="karras", seed=-1, batch=1,
              lora=None, lora_strength=0.8, vae=None, prefix="bot_t2i",
              loader="checkpoint"):
    """文生图。loader='checkpoint' 用单文件底模，'diffusers' 用 diffusers 目录。"""
    if loader == "diffusers":
        node1 = {"class_type": "DiffusersLoader",
                 "inputs": {"model_path": ckpt}}
    else:
        node1 = {"class_type": "CheckpointLoaderSimple",
                 "inputs": {"ckpt_name": ckpt}}
    g = {
        "1": node1,
        "4": {"class_type": "EmptyLatentImage",
              "inputs": {"width": int(width), "height": int(height),
                         "batch_size": int(batch)}},
        "8": {"class_type": "SaveImage",
              "inputs": {"filename_prefix": prefix, "images": ["6", 0]}},
    }
    model_src = ["1", 0]
    clip_src = ["1", 1]
    if lora:
        g["10"] = {"class_type": "LoraLoader",
                   "inputs": {"lora_name": lora, "strength_model": float(lora_strength),
                              "strength_clip": float(lora_strength),
                              "model": ["1", 0], "clip": ["1", 1]}}
        model_src = ["10", 0]
        clip_src = ["10", 1]
    g["2"] = {"class_type": "CLIPTextEncode",
              "inputs": {"text": positive, "clip": clip_src}}
    g["3"] = {"class_type": "CLIPTextEncode",
              "inputs": {"text": negative, "clip": clip_src}}
    g["5"] = {"class_type": "KSampler",
              "inputs": {"seed": int(seed), "steps": int(steps), "cfg": float(cfg),
                         "sampler_name": sampler, "scheduler": scheduler,
                         "denoise": 1.0, "model": model_src,
                         "positive": ["2", 0], "negative": ["3", 0],
                         "latent_image": ["4", 0]}}
    vae_src = ["1", 2]
    if vae:
        g["11"] = {"class_type": "VAELoader", "inputs": {"vae_name": vae}}
        vae_src = ["11", 0]
    g["6"] = {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": vae_src}}
    return g


def graph_i2i(ckpt, image_name, positive, negative, width=832, height=1216,
              steps=25, cfg=7.0, denoise=0.6, sampler="dpmpp_2m", scheduler="karras",
              seed=-1, batch=1, lora=None, lora_strength=0.8, vae=None,
              prefix="bot_i2i"):
    """图生图：LoadImage -> VAEEncode -> KSampler(denoise<1) -> VAEDecode。"""
    g = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "9": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "8": {"class_type": "SaveImage",
              "inputs": {"filename_prefix": prefix, "images": ["6", 0]}},
    }
    model_src = ["1", 0]
    clip_src = ["1", 1]
    if lora:
        g["10"] = {"class_type": "LoraLoader",
                   "inputs": {"lora_name": lora, "strength_model": float(lora_strength),
                              "strength_clip": float(lora_strength),
                              "model": ["1", 0], "clip": ["1", 1]}}
        model_src = ["10", 0]
        clip_src = ["10", 1]
    g["2"] = {"class_type": "CLIPTextEncode",
              "inputs": {"text": positive, "clip": clip_src}}
    g["3"] = {"class_type": "CLIPTextEncode",
              "inputs": {"text": negative, "clip": clip_src}}
    vae_src = ["1", 2]
    if vae:
        g["11"] = {"class_type": "VAELoader", "inputs": {"vae_name": vae}}
        vae_src = ["11", 0]
    g["12"] = {"class_type": "VAEEncode",
               "inputs": {"pixels": ["9", 0], "vae": vae_src}}
    g["5"] = {"class_type": "KSampler",
              "inputs": {"seed": int(seed), "steps": int(steps), "cfg": float(cfg),
                         "sampler_name": sampler, "scheduler": scheduler,
                         "denoise": float(denoise), "model": model_src,
                         "positive": ["2", 0], "negative": ["3", 0],
                         "latent_image": ["12", 0]}}
    g["6"] = {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": vae_src}}
    return g


def graph_video(ckpt, motion_model, positive, negative, width=512, height=512,
                steps=4, cfg=1.5, frames=16, fps=8, seed=-1, batch=1,
                sampler="euler", scheduler="normal", context_length=16, lora=None,
                lora_strength=0.8, prefix="bot_video", beta_schedule="autoselect",
                vae=None):
    """文生视频：AnimateDiff 运动模块 + 逐帧采样，输出交给 VideoHelperSuite 合成 GIF。

    依赖自定义节点：ComfyUI-AnimateDiff-Evolved（ADE_AnimateDiffLoaderGen1）、
    ComfyUI-VideoHelperSuite（VHS_VideoCombine）。节点缺失时调用方应先检查 has_node。
    """
    # context_length 必须留在运动模块的训练窗口（AnimateDiff v1/v2/v3 = 16 帧）内。
    # 一旦把它调到与总帧数相同的 24/32，画面会在采样过程中「溶解」成一片灰糊
    # （2026-10-13 实测），所以这里做硬性上限保护。
    context_length = max(1, min(int(context_length), 16))
    g = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "20": {"class_type": "ADE_AnimateDiffLoaderGen1",
               "inputs": {"model": ["1", 0], "model_name": motion_model,
                          "beta_schedule": beta_schedule,
                          "context_options": ["22", 0]}},
        "22": {"class_type": "ADE_AnimateDiffUniformContextOptions",
               "inputs": {"context_length": int(context_length),
                          "context_stride": 1, "context_overlap": 4,
                          "context_schedule": "uniform", "closed_loop": False}},
        "4": {"class_type": "EmptyLatentImage",
              "inputs": {"width": int(width), "height": int(height),
                         "batch_size": int(frames)}},
        "2": {"class_type": "CLIPTextEncode",
              "inputs": {"text": positive, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode",
              "inputs": {"text": negative, "clip": ["1", 1]}},
        "5": {"class_type": "KSampler",
              "inputs": {"seed": int(seed), "steps": int(steps), "cfg": float(cfg),
                         "sampler_name": sampler, "scheduler": scheduler,
                         "denoise": 1.0, "model": ["20", 0],
                         "positive": ["2", 0], "negative": ["3", 0],
                         "latent_image": ["4", 0]}},
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0],
                                                    "vae": ["1", 2]}},
        "30": {"class_type": "VHS_VideoCombine",
               "inputs": {"images": ["6", 0], "frame_rate": int(fps),
                          "loop_count": 0, "filename_prefix": prefix,
                          "format": "image/gif", "pingpong": False,
                          "save_output": True}},
    }
    if vae:
        g["11"] = {"class_type": "VAELoader", "inputs": {"vae_name": vae}}
        g["6"]["inputs"]["vae"] = ["11", 0]
    return g


def graph_wan_t2v(unet, text_encoder, vae, positive, negative, width=480, height=480,
                  length=33, steps=28, cfg=6.0, shift=8.0, sampler="uni_pc",
                  scheduler="simple", seed=-1, fps=16, prefix="wan_t2v",
                  out_format="video/h264-mp4"):
    """Wan2.1-T2V-1.3B 文生视频（真·视频模型）。

    与 AnimateDiff 的区别：这是时空扩散模型本身，不需要 SD1.5 底模与运动模块。
    官方推荐参数：480×832 / 81 帧 / 30 步 / cfg 6 / uni_pc + simple / shift 8；
    本机 4GB 可用显存下默认缩小到 480×480 / 33 帧，先保证能跑通。
    """
    return {
        "10": {"class_type": "UNETLoader",
               "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "11": {"class_type": "CLIPLoader",
               "inputs": {"clip_name": text_encoder, "type": "wan"}},
        "12": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "13": {"class_type": "ModelSamplingSD3",
               "inputs": {"model": ["10", 0], "shift": float(shift)}},
        "2": {"class_type": "CLIPTextEncode",
              "inputs": {"text": positive, "clip": ["11", 0]}},
        "3": {"class_type": "CLIPTextEncode",
              "inputs": {"text": negative, "clip": ["11", 0]}},
        "4": {"class_type": "EmptyHunyuanLatentVideo",
              "inputs": {"width": int(width), "height": int(height),
                         "length": int(length), "batch_size": 1}},
        "5": {"class_type": "KSampler",
              "inputs": {"seed": int(seed), "steps": int(steps), "cfg": float(cfg),
                         "sampler_name": sampler, "scheduler": scheduler,
                         "denoise": 1.0, "model": ["13", 0],
                         "positive": ["2", 0], "negative": ["3", 0],
                         "latent_image": ["4", 0]}},
        "6": {"class_type": "VAEDecode",
              "inputs": {"samples": ["5", 0], "vae": ["12", 0]}},
        "30": {"class_type": "VHS_VideoCombine",
               "inputs": {"images": ["6", 0], "frame_rate": int(fps), "loop_count": 0,
                          "filename_prefix": prefix, "format": out_format,
                          "pingpong": False, "save_output": True}},
    }


def graph_video_from_image(ckpt, image_name, motion_model, positive, negative,
                           width=512, height=512, steps=4, cfg=1.5, frames=16, fps=8,
                           seed=-1, denoise=0.65, sampler="euler", scheduler="normal",
                           context_length=16, prefix="bot_video_i2v",
                           beta_schedule="autoselect"):
    """图生视频：参考图缩放 -> VAEEncode -> 复制成 N 帧 -> AnimateDiff 采样。

    两个关键点（2026-10-13 修正）：
        * 参考图先缩放到配置尺寸：否则会按原图尺寸出图（1024x1024 的 16 帧在本机
          4GB 显存下既慢又糊）。
        * denoise 必须 < 1：denoise=1 等于完全重噪，参考图会被丢掉，效果退化成
          「按参考图尺寸跑文生视频」。
    """
    g = graph_video(ckpt, motion_model, positive, negative, width=width, height=height,
                    steps=steps, cfg=cfg, frames=frames, fps=fps, seed=seed,
                    sampler=sampler, scheduler=scheduler,
                    context_length=context_length, prefix=prefix,
                    beta_schedule=beta_schedule)
    g["5"]["inputs"]["denoise"] = float(denoise)
    g["9"] = {"class_type": "LoadImage", "inputs": {"image": image_name}}
    g["13"] = {"class_type": "ImageScale",
               "inputs": {"image": ["9", 0], "upscale_method": "lanczos",
                          "width": int(width), "height": int(height),
                          "crop": "center"}}
    g["12"] = {"class_type": "VAEEncode",
               "inputs": {"pixels": ["13", 0], "vae": ["1", 2]}}
    g["4"] = {"class_type": "RepeatLatentBatch",
              "inputs": {"samples": ["12", 0], "amount": int(frames)}}
    return g
