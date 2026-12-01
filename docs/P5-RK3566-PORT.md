# P5 / RK3566 适配记录（有道词典笔 778）

> 目标机实测：`YoudaoDictionaryPen-778`，`rockchip,rk3566-almond-v2`，
> Linux 4.19.161 aarch64，面板逻辑画布 **960×266**（DSI 原生 480×960，weston 转 90°）。

## 一、设备侧与 X6 Pro 的差异（实测，非推断）

| 项 | PenCG 假设（X6 Pro / RK3562） | 本机（RK3566） |
|---|---|---|
| GStreamer | 1.22 | **1.14.4** |
| rockchip 插件 | 新版 | **1.10.0**（`mppvideodec` 一个属性都没有） |
| kmssink 属性 | 有 `force-aspect-ratio` | **没有**（1.14 版），有 `plane-id` / `can-scale` / `restore-crtc` / `render-rectangle` |
| 视频平面 | `plane-id=76` | **96**（kmssink 自动选中：connector 173 / crtc 65 / plane 96，RK3566 VOP2 的 `Cluster0-win0`） |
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

## 三、改完之后的现场（2026-12-01 实测）

链路全部打通：ICE（STUN 打洞 + consent）→ DTLS 1.2 → SRTP → RTP 组帧 → `mppvideodec`
→ `videoflip` → `kmssink plane-id=96`，出画 **295 帧**（≈10 秒）。

然后：

```
#2 decoder stalled 1014 ms (pushed=515 parsed=515 vdecin=515 decoded=295 shown=295, queue=0)
   -> READY reset to re-instantiate decoder (recovery 2/3)
#2 video sink stalled 2532 ms (...) -> request IDR (PLI)
#2 video still frozen 4056 ms after PLI -> asking JS to reconnect
emit #2: {"t":"error","msg":"video sink frozen","code":-7}
```

以及 dmesg 里刷屏的 VOP2 欠载：

```
rockchip-vop2 fe040000.vop: [drm:vop2_isr] *ERROR* POST_BUF_EMPTY irq err at vp0
vop2_isr: 476316 callbacks suppressed
```

`POST_BUF_EMPTY` = 视频平面在 vsync 前没拿到新帧，平面就会闪成黑 —— 这就是「黑屏一直在闪」。
根因是码流被饿死：`bitrateKbps=22~36`、`fps=3`、`aPkts=0`（音频包一个都没来），
与 720p「流畅」档应有的 1~2 Mbps 差两个数量级。

**首要怀疑是网络路径**：当时笔连的是平板热点（2.4 GHz / 72 Mbit/s，SSID 为 MatePad Pro 热点，
外网走平板的移动网络），STUN 映射到的公网地址 `223.104.250.63` 属于移动数据网段。
换到固定宽带（5 GHz）再测一次才能排除。

## 四、待办

1. 换网络复测，确认码率能否升到 Mbps 量级
2. 音频：`aPkts=0` 需要确认是网关没发，还是 SDP 里 opus(111) 的接收没起来
3. 旋转：把 `videoflip`（CPU 全帧旋转）换成硬件平面旋转
   （RK3566 VOP2 的 `Cluster0/1` 平面在 DRM state 里带 `rotation` 属性，待验证是否支持 rotate-90）
4. 若网络确认没问题而解码仍停摆：按 `docs/BUGFIX-bug3-bug4-gst.md` 的排查路径复采
   `pushed/parsed/vdecin/decoded` 四段探针数据
