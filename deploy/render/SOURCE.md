# 渲染组件的许可与源码获取方式 / License and source code availability

本目录随渲染容器镜像分发；主服务镜像（agents）里的 ffmpeg / ffprobe 是同一份编译产物（/opt/lucia-ffmpeg 原样拷入），本目录随它一起分发。
说明镜像里自行编译的视频组件用的是什么许可、对应源码在哪里。
This directory ships inside the render container image, and inside the main service (agents) image, which carries
the very same build of ffmpeg / ffprobe (/opt/lucia-ffmpeg copied as is). It states the licenses of the self-built video
components and where their complete corresponding source code is.

## 组件 / Components

| 组件 Component | 版本 Version | 许可 License |
|---|---|---|
| FFmpeg（ffmpeg / ffprobe / libav*） | @FFMPEG@ | 本构建为 **@TIER@** 档：gpl = GNU GPL v2 或更高版本；lgpl = GNU LGPL v2.1 或更高版本（以 `ffmpeg -L` 输出为准） |
| nv-codec-headers（仅编译时头文件 / build-time headers only） | @NVH@ | MIT 式（见 licenses/nv-codec-headers.LICENSE.txt） |
| OpenColorIO | @OCIO@ | BSD-3-Clause |
| minizip-ng（静态链接进 OpenColorIO） | @MZ@ | zlib License |

架构 / Architecture：@ARCH@。完整构建参数：运行 `ffmpeg -buildconf`，或见 buildconf.txt；各源码包的下载地址与 sha256 见 BUILDINFO.json。
Full build configuration: run `ffmpeg -buildconf` or read buildconf.txt; download URLs and sha256 of every source
package are listed in BUILDINFO.json.

## 完整对应源码 / Complete corresponding source code

- `source/` 下是本构建实际编译的 FFmpeg 源码包与 nv-codec-headers 源码包（与官方发布文件逐字节相同，sha256 见 BUILDINFO.json）。
  The FFmpeg and nv-codec-headers source archives actually compiled, byte-identical to the upstream releases.
- `source/recipe/` 下是控制编译与安装的全部脚本和参数（build_ffmpeg.sh、configure.*、build-deps.*、sources.lock）。
  All scripts and parameters used to control compilation and installation.
- OpenColorIO 与 minizip-ng 的源码可从 BUILDINFO.json 里的官方地址按同一 sha256 取得。
  OpenColorIO and minizip-ng sources are available from the upstream URLs in BUILDINFO.json (same sha256).
- 其余运行库来自 Debian 官方软件源，包名与版本见 runtime-packages.versions.txt；对应源码可从 Debian 软件源
  （含 snapshot.debian.org 历史归档）按同一版本取得。
  All other runtime libraries are unmodified Debian packages (see runtime-packages.versions.txt); their source is
  available from the Debian archive, including snapshot.debian.org, at the same versions.

## 替换库 / Relinking

FFmpeg 以动态库形式安装在 /opt/lucia-ffmpeg/lib，可以用自行编译的同版本库替换。
FFmpeg is installed as shared libraries under /opt/lucia-ffmpeg/lib and can be replaced with your own build.

## 取得源码副本 / Obtaining a copy of the source

FFmpeg 的完整对应源码已随本镜像附在 `source/`。本镜像里其余以 GPL / LGPL 许可的组件（含 Debian 的 libx264 / libx265
等运行库），可按产品《GPL 书面要约》索取完整对应源码：该要约自我们最后一次分发相应版本起至少三年有效、对任何第三方有效、
只收取实际分发成本；要约全文与联系方式见应用内「设置 → 开源许可」，或交付包 `legal/offer.zh.md` / `legal/offer.en.md`。
The complete corresponding source of FFmpeg is included in `source/`. For the other GPL / LGPL components in this image
(including Debian runtime libraries such as libx264 / libx265), complete corresponding source is available under the
product's GPL Written Offer — valid for at least three years from our last distribution of the version concerned, to any
third party, for no more than the actual cost of distribution. The full offer and contact details are in the app under
Settings → Open-source licences, and in the installation kit as `legal/offer.en.md` / `legal/offer.zh.md`.
