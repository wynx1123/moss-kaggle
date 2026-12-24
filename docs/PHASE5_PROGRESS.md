# Phase 5 执行记录

更新日期：2026-12-09。

本文保留最初参数预检增量的历史记录。后续视频 / SeedVR2 执行、持久队列、图库与 Range、FFmpeg，以及 Phase 6–8 已继续实现，当前逐项状态见 [完整实现与验收记录](IMPLEMENTATION_PROGRESS.md)。以下“首个增量”描述仅指预检路由本身；真实 GPU / 平台验收仍未完成。

## 首个增量

- 模型 profile 区分 MiniMax H3、Wan 与 LTX-Video 的尺寸、帧数和帧率要求。
- 纯函数负责 32 倍数对齐、秒数与合法帧数换算、重叠帧裁剪计算，以及 SeedVR2 的 `4n+1` 批帧约束。
- Python 与 Cloudflare 提供只做参数计算的预检接口，沿用管理接口的 Cookie 会话鉴权、同源校验和 `Cache-Control: no-store`。
- 现有图片队列拒绝未接入的视频 / SeedVR2 任务，避免把它们作为图片任务执行。

### 预检接口

两种部署使用相同的相对路径；双引擎入口自动保留 `/koma` 或 `/koma-colab` 前缀。

| 路由 | 用途 |
|---|---|
| `GET /api/video/profiles` | 返回模型 profile 与预检能力 |
| `POST /api/video/validate` | 校验视频或 SeedVR2 请求，返回规范化参数、错误与建议 |

两个接口都要求有效 `koma_session` Cookie，第三方 Bearer API key 无法访问。POST 还必须带匹配站点的 `Origin`、使用 `application/json`，请求体最多 16 KiB。模型能力和参数校验结果包含 `preflight_only: true`，成功预检不代表已排队或已开始执行。

Python 以公网 `Origin` 与保留的 `Host` 匹配，兼容 HTTPS 入口转发到内部 HTTP 服务；必须提供 `Origin`，并拒绝 `Sec-Fetch-Site: cross-site`，不信任任意 forwarded 头。Cloudflare 校验公开请求的 origin。两端保持相同的公网来源边界，内部代理使用的协议可以不同。

未登录返回 401；跨站 POST 返回 403；畸形 JSON、非对象 JSON 或参数校验失败返回 400；请求体过大返回 413；媒体类型错误返回 415；不支持的方法返回 405。响应使用 `Cache-Control: no-store`。

视频预检示例：

```json
{
  "job_type": "video",
  "profile": "minimax-h3",
  "width": 512,
  "height": 896,
  "frames": 22,
  "fps": 24,
  "vram_gb": 15,
  "vae_tiling": true,
  "offload": true
}
```

成功响应包含 `ok: true`、`job_type`、`parameters`、`errors: []`、`warnings` 和 `preflight_only: true`。上述示例的 `parameters.duration_sec` 为 `0.916667`，低显存建议在 `warnings` 中返回；建议不会把参数改写成另一组值。参数错误响应为 `ok: false`、`parameters: null`、`warnings: []`，`errors` 逐项提供 `field`、`code` 与 `message`。

| 请求类型 | 字段与应用约束 |
|---|---|
| 视频必填 | `job_type=video`、`profile`、`width`、`height`、`frames`、`fps` |
| 视频数值 | 宽高 32–8192 且为 32 倍数；帧数上限 4096，实际有效值同时满足 profile 步长；H3 最少 22 帧，Wan 最少 5 帧，LTX 最少 9 帧 |
| 视频可选 | `vram_gb` 为 1–1024；`vae_tiling`、`offload` 为布尔值，默认 false |
| 拼接预估 | `segment_frames` 为 1–64 段的合法帧数数组；`overlap_frames` 为所有接缝共用的整数，或长度为段数减一的整数数组，默认 0；每个重叠值必须小于相邻两段帧数 |
| 精修必填 | `job_type=seedvr2`、`media_type=image` 或 `video` |
| 精修目标 | `scale` 为 1.5 / 2 / 4，默认 2；或使用 128–8192 的整数 `target_short_edge`，两个目标字段互斥 |
| 精修可选 | `denoise` 为 0–1，默认 0；`color_correction` 为 wavelet / adain，默认 wavelet；`tile_size` 为 0 或 128–2048 的 64 倍数，默认 512 |
| 精修批帧 | `batch_size` 为 1–257 且满足 `4n+1`，单图只能为 1，视频默认 5 |

数值字段使用 JSON 数字，布尔字段使用 JSON 布尔值，选择字段使用表中指定的字符串。数字字符串、空值、非有限数和未知字段都会被拒绝。SeedVR2 的降噪、分块等字段目前属于应用预检契约，尚未适配上游节点输入，不能直接当作 SeedVR2 工作流参数发送。

`duration_sec` 统一表示播放时长 `frames / fps`，保留到小数点后 6 位。拼接预估只裁掉后段重复的开头，输出 `stitch_plan.trim_start_frames`、`kept_frames`、`total_frames` 与拼接后时长，不执行 ffmpeg。纯函数 `snap32`、`snapFrameCount` 和 `secondsToFrames` 支持 nearest / floor / ceil，并在允许范围内夹紧；接口本身严格校验输入，不会静默对齐。

## 规则依据

交接蓝图中的 Wan / LTX 共同 `1+4k` 规则需要拆分：

| Profile | 空间对齐 | 帧数规则 | 依据 |
|---|---|---|---|
| MiniMax H3 | 宽高为 32 的倍数 | `5+17k`，24 fps | [ComfyUI 官方 H3 指南](https://docs.comfy.org/tutorials/video/minimax/minimax-h3) |
| Wan | 本应用统一为 32 倍数 | `4k+1` | [Wan2.2 官方仓库](https://github.com/Wan-Video/Wan2.2) |
| LTX-Video（原始 v0.9.x 系列） | 宽高为 32 的倍数 | `8k+1` | [LTX-Video 官方仓库](https://github.com/Lightricks/LTX-Video) |
| SeedVR2 | 随后续工作流能力确定 | `batch_size=4k+1` | [SeedVR2 节点仓库](https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler)、[ComfyUI 官方指南](https://docs.comfy.org/tutorials/upscaling/seedvr2) |

H3 的预检帧率固定为 24 fps；Wan / LTX 的本应用换算选项为 16 / 24 / 25 fps。最少帧数、最大尺寸、帧数上限、精修字段范围都是当前应用的守卫策略，后续接入工作流仍需核对具体模型版本与节点能力。参数通过预检只说明符合当前 profile 的数值约束；显存提示属于保守建议，不能保证具体模型、精度、节点或工作流不会 OOM。

`ltx-video` profile 只覆盖上述原始 LTX-Video 系列，不代表 [LTX 2.5](https://docs.comfy.org/tutorials/ltx/ltx-2-5) 的参数契约。SeedVR2 官方指南已有原生内置节点说明；后续应先探测运行时节点能力，再决定使用内置节点或自定义节点，本轮没有实现两者的工作流适配。

## 后续实现状态（2026-12-09 更新）

- [x] 接入实际视频 / SeedVR2 工作流、参考图与输入媒体能力探测。
- [x] 同时扩展 SQLite 与 D1 / Durable Objects 队列，支持真正的 `job_type: video | seedvr2` 派发、取消、重试与结果入库。
- [x] 实现 MP4 / WebM 入库、媒体元数据与封面图，保护删除墓碑。
- [x] 实现 Python 大文件流式读取、Cloudflare R2 Range 和 HTTP 206 播放。
- [x] 实现 ffmpeg / ffprobe 能力检查、抽帧、重叠裁剪和拼接。
- [x] 接入视频工坊与 SeedVR2 前端入口、视频卡片和灯箱播放。
- [ ] 使用真实 Colab L4 / A100 验收 Ref2V → 入库 → 拖动进度条 → 尾帧续写 → 拼接。

自动化执行协议和媒体测试已补齐；尚未进行真实账号/GPU生成和线上部署验收。

## 首个增量的历史验证记录

浏览器与 Worker 共用 `web/src/videoUtils.js`；Python 镜像位于 `panel/video_constraints.py`。双端使用 `tests/fixtures/video_preflight_cases.json` 的共享向量检查结果一致性；HTTP 鉴权、请求体边界与队列隔离分别由 `tests/test_phase5_video.py`、`cloudflare/tests/phase5-video.test.mjs` 验证。

- 独立审查穷举了 1–8192 尺寸和 1–4096 帧的舍入边界，并验证重叠裁剪不会把同一接缝裁掉两次。
- 独立审查比较了 capabilities 与 646 组数值 / 类型变异请求，Python 和 JavaScript 的结构化响应一致。
- `videoUtils.js` 单独运行 Node 覆盖率统计：行、分支、函数覆盖率均为 100%。

以下是首个参数预检增量当时的历史验证记录，不代表 Phase 5–8 当前工作区的最终数字。当前结果见 [IMPLEMENTATION_PROGRESS.md](IMPLEMENTATION_PROGRESS.md) 的“本轮最终验证”。测试进程清除代理变量，Python 设置 `KOMA_DISABLE_QUEUE_WORKER=1`。

| 验证 | 命令 | 结果 |
|---|---|---|
| Python 全量 | `python -m pytest -q` | 671 passed，4 skipped；4 项既有 FastAPI `on_event` 弃用警告 |
| Panel 共享脚本 | `node --test tests/progress.test.js tests/artists.test.js tests/power_controls.test.js tests/recent_results.test.js` | 23 passed |
| React Studio | `npm --prefix web test`、`npm --prefix web run build` | 32 passed，生产构建通过 |
| Cloudflare | `npm --prefix cloudflare run check` | 77 passed，资源同步构建与 `wrangler deploy --dry-run` 通过 |

安全模式扫描覆盖 268 个源码文件，仅命中 2 处既有测试中的重复十六进制假 Token，未发现新增真实凭据；`git diff --check` 通过。没有进行线上部署。以上结果不能替代视频入库、206 播放或真实生成的验收。
