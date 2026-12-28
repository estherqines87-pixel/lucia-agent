"""媒体解码助手（GPL 隔离）。

pillow-heif（轮子自带 x265·整体 GPLv2）与 PyAV（轮子自带的 FFmpeg 启用了 x264 / x265）不再在我方服务进程里加载，
改由独立的助手进程（worker.py）加载，我方经管道传文件字节 / 路径与参数、拿回像素 / PCM 字节与 JSON 元数据。

- worker.py：独立进程（**全项目唯一 import pillow_heif / av 的文件**·不能被 import）；
- wire.py / sandbox.py：管道协议与笼子（只用标准库·两端共用）；
- client.py：主服务这端（进程池 / 期限 / 各项操作）；
- heif.py：主服务里的 HEIF 读取插件（取代 pillow_heif.register_heif_opener）；
- fw_import.py：加载 faster-whisper 而不加载 PyAV；
- guard.py：本进程有没有加载它们的自检。

本包的 __init__ 不 import 任何子模块（谁用谁 import）。
"""
