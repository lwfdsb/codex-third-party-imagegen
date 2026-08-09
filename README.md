# Codex Third-party Imagegen

一个 Codex 生图插件。它可以调用自定义的第三方 HTTP 生图接口，把返回结果校验后保存为本地图片。

接口端点不是写死的。你可以从命令行、环境变量或 provider 配置中指定完整的生图 URL，也可以映射非 OpenAI 格式的请求字段和响应字段。

## 功能

- 支持 OpenAI-compatible 同步生图接口
- 支持任意 `http://` 或 `https://` 生图端点
- 支持 base64、图片 URL 和直接图片响应
- 支持 RFC 6901 JSON Pointer 自定义请求和响应结构
- API key 只从环境变量读取，日志和错误信息会脱敏
- 下载图片时默认不转发生成请求的认证头
- 跨域下载会检查 HTTPS、解析后的 IP 和每次重定向
- 校验文件大小、图片格式和基本完整性后再写入本地
- 默认不覆盖同名文件，会自动生成 `-v2`、`-v3` 文件名

当前版本只处理同步 JSON 或直接图片响应。异步任务轮询、multipart 上传和图生图需要按具体供应商增加适配器。

## 安装

把这个仓库添加为 Codex marketplace：

```powershell
codex plugin marketplace add lwfdsb/codex-third-party-imagegen
```

然后在 Codex 的插件页面安装 `third-party-imagegen`。安装后新建一个任务，让 Codex 重新加载插件。

## 配置接口端点

端点优先级如下：

1. 命令行 `--endpoint-url`，旧参数 `--url` 仍然兼容
2. 环境变量 `THIRD_PARTY_IMAGEGEN_URL`
3. provider 配置中的 `endpoint_url`
4. 旧 provider 配置中的 `url`

### 最简单的 OpenAI-compatible 配置

PowerShell 当前会话：

```powershell
$env:THIRD_PARTY_IMAGEGEN_URL = "https://provider.example/v1/images/generations"
$env:THIRD_PARTY_IMAGEGEN_API_KEY = "your-api-key"
$env:THIRD_PARTY_IMAGEGEN_MODEL = "your-image-model"
```

不要把真实 API key 提交到仓库。插件会自动把 `THIRD_PARTY_IMAGEGEN_API_KEY` 作为 Bearer token 使用。

### 使用 provider 配置

将 `config.example.json` 作为模板，在用户目录创建：

```text
~/.codex/third-party-imagegen.json
```

示例：

```json
{
  "name": "my-image-provider",
  "endpoint_url": "https://api.example.com/v1/images/generations",
  "headers": {
    "Authorization": "Bearer ${THIRD_PARTY_IMAGEGEN_API_KEY}"
  },
  "defaults": {
    "model": "replace-with-provider-model",
    "size": "1024x1024",
    "count": 1
  }
}
```

非 OpenAI 格式接口的完整字段映射见 [configuration.md](skills/third-party-imagegen/references/configuration.md)。配置中的字符串支持 `${ENV_NAME}` 插值；缺少对应环境变量时，请求会直接停止。

如果 `THIRD_PARTY_IMAGEGEN_URL` 或 `--endpoint-url` 把一个带自定义头的 provider 配置切换到不同 origin，客户端会停止请求，避免把旧 provider 的凭据发给新地址。需要切换供应商时，请使用匹配的 provider 配置。

## 在 Codex 中使用

安装并设置环境变量后，可以直接说：

```text
用我的第三方生图 API 生成一张雨夜霓虹街道，保存到当前项目的 output/imagegen。
```

插件会先构造请求。第一次使用新供应商时，会先执行脱敏的 dry run，确认请求结构后再调用付费接口。

## 直接运行客户端

先做不联网的 dry run：

```powershell
python .\skills\third-party-imagegen\scripts\imagegen.py `
  --endpoint-url "https://provider.example/v1/images/generations" `
  --prompt "A cinematic neon street in the rain" `
  --model "your-image-model" `
  --size "1024x1024" `
  --out-dir ".\output\imagegen" `
  --name "neon-street" `
  --dry-run
```

确认脱敏后的 URL、headers 和 body 正确，再移除 `--dry-run`。

中文或多行提示词在 Windows 上建议保存为 UTF-8 文件，并改用：

```powershell
--prompt-file ".\prompt.txt"
```

## 自定义请求结构

provider 配置可以把运行变量映射到任意 JSON Pointer。例如：

```json
{
  "endpoint_url": "${PROVIDER_IMAGE_URL}",
  "headers": {
    "X-API-Key": "${PROVIDER_IMAGE_API_KEY}"
  },
  "request": {
    "template": {
      "input": {},
      "parameters": {}
    },
    "fields": {
      "prompt": "/input/text",
      "model": "/parameters/model",
      "count": "/parameters/samples",
      "seed": "/parameters/seed"
    }
  },
  "response": {
    "items_path": "/result/images",
    "base64_path": "",
    "url_path": null
  }
}
```

可用 `--var NAME=TEXT` 传字符串，或用 `--var-json NAME=JSON` 保留数字、布尔值和 `null` 类型。

## 下载地址和 HTTP 安全

接口返回图片 URL 时，默认规则如下：

- 与生图端点同 origin 的地址可以下载
- 所有跨 origin 地址都必须精确写进 `response.allowed_download_origins`
- 跨 origin 的 localhost、私网、链路本地地址还需要 `response.allow_private_network: true`
- 每次重定向都会重新检查，跨 origin 后只保留 `Accept` 和 `User-Agent`
- `response.download_headers` 只会发往同 origin 或 `response.allowed_download_origins` 中的精确 origin

需要访问可信的本地图片服务时，在 provider 配置中明确加入：

```json
{
  "response": {
    "allowed_download_origins": [
      "http://127.0.0.1:8080"
    ],
    "allow_private_network": true
  }
}
```

带认证头的外部生图或图片下载端点默认必须使用 HTTPS。loopback 开发地址可以使用 HTTP；其他可信开发服务需要在 provider 配置顶层显式设置 `"allow_insecure_http": true`。

PNG、JPEG、GIF 和 BMP 可以只用 Python 标准库校验。WebP 和 AVIF 需要 Pillow：

```powershell
python -m pip install Pillow
```

## 测试

核心客户端和常见图片格式只使用 Python 标准库。运行：

```powershell
python -m unittest discover -s .\skills\third-party-imagegen\tests -v
```

## License

[MIT](LICENSE)
