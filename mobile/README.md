# Koma Studio Android

轻量客户端保存最多 20 套 HTTPS 工作台地址。工作台在独立的第一方 WebView 中登录，Cookie 仅保存在设备本地；返回服务器列表后可导入系统分享的 PNG/JPEG/WebP 图片，或开启前台队列通知。点击通知栏的停止按钮结束轮询。后台服务最长运行 5 小时，不保存登录 Cookie 到磁盘。

## 构建

准备 Node.js 22+、Java 21、Android SDK 35，然后运行：

    npm --prefix mobile ci
    npm --prefix mobile run sync
    cd mobile/android
    # Windows 使用 gradlew.bat assembleDebug
    bash gradlew assembleDebug

SDK 路径在本地 local.properties 中设置；此文件禁止提交。APK 位于 app/build/outputs/apk/debug/app-debug.apk。GitHub Actions 同样构建并保留 APK。

2026-12-09 已在 Windows 实际编译并通过 apksigner verify；可安装的开发包在仓库私有输出目录 output/android/koma-studio-3.0.0-debug.apk。它使用开发签名；正式发布需使用自己的签名密钥在私密 CI secret 或本地签名，不把 keystore 写入仓库。尚未执行真实 Android 设备安装、分享和后台休眠验收。
