# 阿里百炼模型配置

在 AI 配置 → 模型配置 → 添加模型中选择「阿里百炼」。默认填入 `qwen-plus`，也可填写百炼控制台已开通的其他兼容型号。当前接入大语言模型，使用 OpenAI 兼容 Chat Completions 和非思考 JSON 输出。

默认 API 地址 `https://dashscope.aliyuncs.com/compatible-mode/v1` 对应北京地域，需使用同地域的 API Key。密钥在页面输入，由服务端加密保存，不写入仓库。

官方推荐业务空间专属域名。若使用专属地址，将控制台提供的完整 Base URL 追加到 `backend/.env` 的 `MODEL_ENDPOINTS`（逗号分隔，保留已有地址），重启 API 后即可选择。例如 `https://llm-xxx.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`，不能包含 `/chat/completions`。不要填写占位地址。

价格以所选地域、具体模型、上下文长度和账号计费规则为准；在高级设置中填写输入、输出单价及单条、30 天滚动预算，缓存单价按实际规则填写。现有系统使用固定单价估算，不等于供应商阶梯账单。

保存后先测试连接（会产生调用费用），确认成功后再设为默认。添加模型本身不改变当前默认模型，也不自动开启模型生成。若服务端为 Mock 模式，仍不会请求真实模型。

官方文档：https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope
