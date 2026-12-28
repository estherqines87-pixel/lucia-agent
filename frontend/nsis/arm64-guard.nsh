; Windows on Arm 专用安装包的「装错机器」拦截。
; 只在 npm run dist:win:arm64 里经命令行 -c.nsis.include 引入；x64 安装包不带它，行为一字不变。
; 为什么要它：electron-builder 只打 arm64 一个架构时，安装包在普通 x64/x86 电脑上不会拦——
; 它的选包逻辑（app-builder-lib/templates/nsis/include/extractAppPackage.nsh）认不出本机架构，
; 什么都不解压，最后装出一个打不开的空程序。x64 安装包自带「需要 64 位 Windows」那一道
; （common.nsh 的 check64BitAndSetRegView），这里给 arm64 安装包补上同等的一道。
; 判断用的 IsNativeARM64 与 electron-builder 自己选装哪个架构用的是同一个宏。
; 本文件不能放到 build/installer.nsh：那是 electron-builder 的默认 include，会被 x64 包也带上。

!macro customInit
  ${IfNot} ${IsNativeARM64}
    MessageBox MB_OK|MB_ICONSTOP "这个安装包只适用于 ARM 版 Windows（如 NVIDIA RTX Spark 笔记本）。$\r$\n这台电脑请安装普通版：LuciaAI-Setup-${VERSION}.exe$\r$\n$\r$\nThis installer is for Windows on Arm only.$\r$\nPlease install LuciaAI-Setup-${VERSION}.exe on this PC.$\r$\n$\r$\nPemasang ini hanya untuk Windows on Arm.$\r$\nSila pasang LuciaAI-Setup-${VERSION}.exe pada PC ini." /SD IDOK
    Quit
  ${EndIf}
!macroend
