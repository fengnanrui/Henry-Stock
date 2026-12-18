# 维护与签发

8.0 是第一个带签名更新器的版本。7.x 需要手动升级一次。三端读取相同的稳定版签名清单，签发操作保留在维护者本机。CI 只读测试，提交源码不会直接替换用户程序。

## 发布一个版本

1. 更新 config.py 的版本、界面、Android versionName 与递增的 versionCode、桌面启动器及说明。版本格式为 8.1 或 8.1.1。先运行测试并审查 git ls-files 和源码归档，不提交任何私钥、个人目录或签名口令。
2. 在干净的 Git 工作区运行 `python tools/portable.py --mac 上一版Mac包.zip --win 上一版Windows包.zip`。先核对上一版签名清单和文件摘要。只复用 runtime，应用文件来自当前项目，校验库来自本地已锁定的 Python 环境。依赖或 ABI 变化时应单独重建两种运行时并核验它们，禁止复用过期依赖。两个输出在 dist 下。
3. 在 android 目录运行 `./gradlew assembleRelease`，用原 Android 签名证书和 Android SDK apksigner 对 APK 签名、验证并与上版比对证书。安装包文件名必须与 updater.filename 一致，例如 dist/Guanchao-8.0-Android.apk。不要把证书私钥或更新签名私钥放入源码、Actions、安装包或对话。
4. 在 GitHub 建草稿 Release，标签为 v 加版本，目标为审核后的源码提交。上传三个安装包、用 git archive 导出的源码和 SHA256SUMS。使用 `gh api repos/fengnanrui/Henry-Stock/releases/发布编号/assets > local/assets.json` 保存草稿资产。运行 `python tools/manifest.py --key 私钥文件路径 --notes "更新说明" --assets local/assets.json`。工具使用 OpenSSL 3+ 的 Ed25519，对三个包逐一核对 GitHub 摘要、签发并用客户端公钥验签。将 updates/latest.json 上传为同名 Release 文件。
5. 核对 Release 和各端包后发布，再提交 updates/latest.json 到 main。用原站及镜像独立检查清单和下载校验。清单有效期 180 天，同版续签也须由原密钥签发。维护者应在到期前签发下一版或同版清单。首次自行分叉需更换仓库、更新公钥和应用签名，不能覆盖上游已安装版本。

## 运行与恢复

桌面端从原始启动脚本进入 bootstrap.py。确认后重启，程序重新验签，解压到独立目录，用内存数据库试载新引擎，再原子替换 local/updates/active.json。试载失败会保留原版本和 rejected.json，账本目录保持不变。若新版启动后出现问题，停服并备份 local，将 active.json 改名保留，若有 previous.json 可复制为 active.json，否则启动原始基线。涉及数据库迁移时应先确认向后兼容。当前版本不自动执行不可逆数据库迁移。请勿在运行中删除更新目录。

Android 使用系统安装器。需要时系统会提示允许该来源安装应用。拒绝时保留当前版本。已卸载或更换签名的应用不能沿用原安装数据。

## 设计参考

- [Sparkle 签名更新](https://sparkle-project.org/documentation/) 和 [Tauri Updater](https://v2.tauri.app/plugin/updater/) 的签名、版本检查与多线路设计。
- [TUF 安全模型](https://theupdateframework.io/docs/security/) 中的回退与冻结风险。本项目使用单个离线签名密钥、已见最高版本、有效期与文件摘要，未实现 TUF 的多角色和密钥轮换协议。
- [GitHub Releases 固定入口](https://docs.github.com/en/repositories/releasing-projects-on-github/linking-to-releases) 和 [Android 应用签名](https://developer.android.com/studio/publish/app-signing)。
