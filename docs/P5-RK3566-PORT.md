# P5 / RK3566 适配记录（有道词典笔 778）

> 目标机实测：`YoudaoDictionaryPen-778`，`rockchip,rk3566-almond-v2`，
> Linux 4.19.161 aarch64，面板逻辑画布 **960×266**（DSI 原生 480×960，weston 转 90°）。

## 一、设备侧与 X6 Pro 的差异（实测，非推断）

| 项 | PenCG 假设（X6 Pro / RK3562） | 本机（RK3566） |
|---|---|---|
| GStreamer | 1.22 | **1.14.4** |
| rockchip 插件 | 新版 | **1.10.0**（`mppvideodec` 一个属性都没有） |
| kmssink 属性 | 有 `force-aspect-ratio` | **没有**（1.14 版），有 `plane-id` / `can-scale` / `restore-crtc` / `render-rectangle` |
| 视频平面 | `plane-id=76` | **66**（kmssink 自动选中 96，但 96 在本机固件上扫不出去，见第三节） |
| 全部平面 | — | 51 / 66 / 81 / 96 / 110 / 124 / 138 / 152 |
| 旋转 | `mppvideodec rotation=270`（VPU 内转） | 插件无 rotation → 需要 `videoflip method=3` 或平面旋转 |

### 缺的 6 个 GStreamer 符号（dlopen 直接失败）

1.20 起才变成真实导出函数的三个 refcount 内联函数 + 三个 appsrc 限额 API：

| `.so` 里的符号 | 本机替代 | 说明 |
|---|---|---|
| `gst_caps_unref` | `gst_mini_object_unref` | 语义完全等价 |
| `gst_buffer_unref` | `gst_mini_object_unref` | 同上 |
| `gst_message_unref` | `gst_mini_object_unref` | 同上 |
| `gst_app_src_set_leaky_type` | `gst_app_src_get_emit_signals` | 无害 getter 当 no-op（默认走 fdsrc，用不到） |
| `gst_app_src_set_max_buffers` | `gst_app_src_get_emit_signals` | 同上 |
| `gst_app_src_get_current_level_buffers` | `gst_app_src_get_current_level_bytes` | 只用于诊断水位，1.14 有 bytes 版 |

用 `tools/p5/patch_syms.py` 做等长改名：把整份旧 `.dynstr` 原样搬到文件尾的新表开头（旧偏移全部保持有效），改 `DT_STRTAB`/`DT_STRSZ` 和 6 条 `dynsym.st_name`，代码段一字节不动。

## 二、两个必须记住的坑

### 1. 扩 `PT_LOAD` 会把 `.bss` 变成垃圾

新的字符串表要落在最后一个 `PT_LOAD` 的 `p_memsz` 之外，否则顶掉 `.bss` 的零页。
更隐蔽的是：**文件尾那段（section header 表所在）在扩了 `p_filesz` 之后会被当成段内容映射进去**，
如果里面不是零，`.so` 的全局变量（包括 `g_mu` 这把锁）一上来就是垃圾值 —— 表现为
`pthread_mutex_lock` 永远拿不到锁 → QuickJS 主线程卡死 → 框架 `Blocked in handler on Main` +
`Kill self after 1 second due to ANR`。

正确做法：把自己挪表的位置定在 `p_offset + p_memsz` 之外，并把 `[旧 filesz 末尾, 新表起点)`
**整段抹零**（顺带丢掉 section header 表，运行时不需要）。

### 2. JS 侧会缓存一次失败

`src/services/native.js` 的 `loadMedia()` 有 `state.mediaTried` 门闩：一次 `.so` 加载失败，
整个 App 生命周期内都不再重试。改完 `.so` 必须**让框架进程重启**（`kill -9 $(pidof miniapp)`，
supervisor 会在十几秒内拉起），只按 home 键只是 `onHide`，不会重新 dlopen。

## 三、`plane-id=96` 是陷阱：能挂上 ≠ 能显示

kmssink 不带 `plane-id` 时自动选中 96（`Cluster0-win0`，connector 173 / crtc 65），
DRM state 里看起来一切正常（`NV12 720x1280 / crtc-pos 266x472+107+244`），
解码器 30fps 稳定出帧、`shown` 也一直涨，**但屏幕全黑**，同时 dmesg 刷：

```
rockchip-vop2 fe040000.vop: [drm:vop2_isr] *ERROR* POST_BUF_EMPTY irq err at vp0
```

纯色 `videotestsrc` 逐平面实测（看屏幕 + 数 `POST_BUF_EMPTY` 增量）：

| plane-id | 名字 | 结果 |
|---|---|---|
| 96 | `Cluster0-win0` | 全黑 |
| 66 | `Smart0-win0` | **正常** |
| 152 | `Smart1-win0` | 无报错 |
| 51 | `Esmart0-win0` | 起流即 Internal data stream error |

⇒ 改用 `plane-id=66` 后画面正常。

## 四、最终结果（2026-12-01 深夜 / 12-02 凌晨实测）

把 `plane-id` 从 96 换成 66 之后，全链路跑通：

```
"bitrateKbps":768~822, "fps":30, "lost":0, "jitterMs":3~7, "decoded":713, "aPkts":>1200
```

画面正常、旋转方向正确（`videoflip method=3`）、音频包也在流。

### 中间走过的弯路（留着，别重踩）

在平面还没找对之前，画面黑着也照样能刷出一堆"看起来像网络问题"的现场：

```
#2 decoder stalled 1014 ms (pushed=515 parsed=515 vdecin=515 decoded=295 shown=295)
#2 video still frozen 4056 ms after PLI -> asking JS to reconnect
emit #2: {"t":"error","msg":"video sink frozen","code":-7}
```

那一阶段 `bitrateKbps=22~36`、`fps=3`、`aPkts=0`，很容易被误判成"网关压制/网络太差"
（当时笔确实挂在 2.4 GHz 平板热点上）。但用 `curl` 单测下载有 900 KB/s、RTT 60 ms、0 丢包，
带宽完全够。**真正的原因是平面扫不出去，画面黑 → 画面不变 → 码率自然低**，
因果是反的：不是网络差导致黑屏，是黑屏导致看起来像网络差。

## 五、待办

1. **音频（未解决）**：包在流（`aPkts>1200`），但无声。两条线索：
   `#2 audio snapshot: Playback Path=? amp(card1#54)=?` —— 本机 mixer 控件名与 X6 Pro 不同
   （`card0=rk817-codec` / `card1=aw883xx` 智能功放）；`fdsink` 写 aplay 管道报
   `Could not write to resource` 后 aplay 以 EOF 退出。ALSA 本体是通的（手工
   `aplay -t raw -f S16_LE -r 48000 -c 2 -` 返回 0）
2. 旋转：`videoflip`（CPU 全帧旋转）实测 720p 30fps 扛得住，先保留；
   硬件路径（kmssink `plane-properties` / librga）暂未打通：`plane-properties` 设 `rotation` 会报
   `could not set property`
3. 上游：已提 issue https://github.com/56dz/PenCG/issues/1
   （源码级 PR 需要 aarch64 交叉工具链，目前只能二进制补丁，暂不提）
