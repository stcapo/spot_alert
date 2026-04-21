# Spot Alert 趋势预警助手 — 服务器部署文档

本文档说明如何使用 [uv](https://github.com/astral-sh/uv) 将该服务部署到 Linux 服务器上持续运行。因为部署中已经做了兼容性处理（只有在 Windows 环境下才会尝试导入使用 `winotify` 弹窗通知），所有推送将自动降级为通过 Pushover 发送到手机端。

## 1. 前置准备

确保您的 Linux 服务器已经可以正常访问外网（并且能连接 Binance 和 Pushover 的 API）。可以是一台 Ubuntu/Debian/CentOS 等系统的 VPS。

## 2. 安装 `uv` 工具

`uv` 是一个用 Rust 编写的超高质量 Python 包管理器。它本身是一个静态构建的文件，完全不需要系统预装任何复杂的 Python 环境配置。

使用以下命令一键在服务器上安装 `uv`：

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

> **提示**：安装最后如果提示可能需要将 `~/.cargo/bin` 加入 `PATH`，请按照终端提示运行类似 `source $HOME/.cargo/env` 来刷新环境变量。或者直接退出 SSH 并重新登录生效。

## 3. 上传项目代码

将本地的当前项目文件夹全量上传到一台服务器的指定目录中，比如 `~/spot_alert/`。你可以通过 Git、SFTP、`scp` 等任何你喜欢的方式上传。

## 4. 运行与验证

在服务器上，进入项目目录，并使用 `uv` 尝试前台跑一次。`uv` 将会自动读取 `pyproject.toml` 中的相关依赖，下载并隔离安装，全自动准备好可运行环境：

```bash
cd ~/spot_alert

# 使用 uv 直接运行
uv run python -m spot_alert.main
```

如果看到类似终端输出 `[系统] WebSockets 客户端启动` 的日志流且没有崩溃，说明环境已经部署就绪，此时你可以使用 `Ctrl+C` 先把程序停止。

## 5. 守护进程运行 (后台持续运行)

为了让程序在 SSH 关闭后也能 24 小时运行，这里提供以下两种方案。通常情况下服务器推荐使用 **Systemd方案** ，更为稳定持久。

### 方案 A：使用 Systemd (长期运行必备推荐，不怕重启)

这可以确保无论什么时候服务器重启或者奔溃退出，都可以系统底层帮你自动随时拉起脚本。

1. 新建 `spot_alert.service` 配置文件：
   ```bash
   sudo nano /etc/systemd/system/spot_alert.service
   ```

2. 填入如下内容（假设项目路径在 `/root/spot_alert` ，视自己的目录位置酌情修改 `WorkingDirectory` 和 `ExecStart`）:
   ```ini
   [Unit]
   Description=Binance Spot Alert Bot (uv running)
   After=network.target

   [Service]
   Type=simple
   User=root
   WorkingDirectory=/root/spot_alert
   # 调用 uv 运行主程序。如果找不到 uv，可写绝对路径比如 /root/.cargo/bin/uv或者当前用户的路径
   ExecStart=/root/.cargo/bin/uv run python -m spot_alert.main
   Restart=on-failure
   RestartSec=5
   
   [Install]
   WantedBy=multi-user.target
   ```

3. 保存后激活并在系统层跑起来：
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable spot_alert
   sudo systemctl start spot_alert
   ```

4. 想要随时回放或者查看日志：
   ```bash
   sudo journalctl -u spot_alert -f
   ```

### 方案 B：使用 `nohup` (随时测试极为方便)

如果你暂时懒得配 systemd 后台自动启动也可以一行命令把它扔到后台后台跑就完事了：

```bash
nohup uv run python -m spot_alert.main > spot.log 2>&1 &
```

* 输入 `tail -f spot.log` 随时实时查看程序输出详情。
* 如果需要关掉它，可以用 `ps -ef | grep spot_alert.main` 找到对应的进程然后 `kill -9 <PID>` 即可。

## 补充说明

* `pyproject.toml` 作为基于 `uv` 的新项目源配置结构，已经根据需求加入了针对 Linux 平台的动态依赖管理（即 `winotify` 只提供在 Windows 的包管理下才会处理安装去避免下载构建失败）。
* 并已在代码测直接利用 `try...except ImportError` 优雅地在非 Windows 用户系统执行时跳过相关本地系统通知（Toast），直接将一切报错规避。在 Linux 服务器会自然降级走网络推送到你的手机端。
