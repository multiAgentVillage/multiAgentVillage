# 课程服务器 HTTPS 网关

[公网工作台](https://62.234.148.122:8080/) · [健康检查](https://62.234.148.122:8080/healthz) · [应用账号配置](../../docs/v4.1-web-auth.md)

本目录记录 v4.1 课程服务器的独立 Compose 项目，运行在 Linux 主机上。普通本地体验只需仓库根目录的 Compose 配置。这里的 IP、证书路径和服务名与课程服务器对应。

## 流量与权限

浏览器连接 8080 端口，Nginx 终止 TLS，将请求转交到同机回环地址上的前端。网关检查 Host 和浏览器提供的 Origin，仅将匹配的来源映射到应用已配置的 HTTPS 源地址。无 Origin 的请求仍由应用执行写入校验。旧 HTTP 浏览链接通过 307 跳转至同端口的 HTTPS 页面。

应用必须先启用网页认证，前端仅在回环地址的 55173 端口提供内部 HTTP 服务。公开入口运行前确认访客返回 `read_only=true` 和 `auth_enabled=true`。管理员与助教分别登录，助教初始配额为每局 0 次模型调用，默认禁止删除存档。账号和证书私钥保留在仓库外。

## 文件与维护

| 文件 | 用途 |
| --- | --- |
| [compose.yaml](compose.yaml) | 启动网关，挂载只读证书目录并配置 HTTPS 健康检查 |
| [nginx.conf](nginx.conf) | 配置 HTTPS、来源检查、旧链接跳转和 WebSocket 转发 |
| [8080.conf](8080.conf) | 已有 campus-web-renew.service 的 systemd 补充配置，续期服务成功后调用检查脚本 |
| [check-cert](check-cert) | 核对证书序列号和健康检查，证书变化时先检查配置再重载 |
| [restore](restore) | 故障时停止新网关并重新启动已保留的旧只读容器 |

课程机的网关目录为 `/home/ubuntu/campus-releases/v41-709389a/public-8080`。应用的六个服务由上一级的 `./campus` 管理。两个网关共用 8080 端口，同一时刻只启动一个。

在网关目录使用以下命令核对配置和运行状态。续期服务每 8 小时检查一次，实际触发时间有随机延迟。

```sh
sudo docker compose config --quiet
sudo docker compose ps
./check-cert
systemctl list-timers campus-web-renew.timer
sudo journalctl -u campus-web-renew.service -n 20
```

在原课程机恢复 HTTPS 时，先核对应用认证、证书和目录挂载，确认原只读容器已停止，再运行 `sudo docker compose up -d --wait`。使用 `./check-cert` 和外部浏览器分别检查证书、回放、登录及退出。若需回退，确认已保留原容器后执行 `./restore`，服务将回到 HTTP 只读模式。

## 上线验收

Edge 通过 TLS 1.3 打开工作台，原 25 人小镇链接正确跳转，17 人生日会回放可见。管理员与助教均能登录并退出。助教混合模板禁用。切换前后保留 13 个已暂停和 37 个已结束的存档。重载后曾出现短暂连接超时，随后 12 次访问抽查均成功。原 443 入口未通过公网直连验证。证书重载已验证，未强制重新签发。
