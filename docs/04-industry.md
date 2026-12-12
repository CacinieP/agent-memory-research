# 工业落地：案例与证据边界

核验日期：2026-12-12。以下来源均为企业自己的工程文章、厂商案例或产品文档；数字和陈述为来源方口径，并非本仓库独立审计。产品能力与合规标注会随版本变化，请以你使用的版本为准。

## 真实企业实践：LinkedIn

[LinkedIn 工程博客（2024-11-26）](https://www.linkedin.com/blog/engineering/generative-ai/behind-the-platform-the-journey-to-create-the-linkedin-genai-application-tech-stack)介绍其 GenAI 应用栈：复用已有消息基础设施记录和同步交互，结合语义搜索与摘要构建 Conversational Memory；从交互经验中提炼语气、通知方式等偏好，称为 Experiential Memory；并通过框架集成。

**能学什么**：复用成熟消息基础设施、把交互记录与派生偏好分开、以框架接口提供共享能力。**不能推断什么**：文章没有证明某个第三方记忆产品带来指定 ROI，也不等于公开了完整实现和线上评估数据。

## 框架客户案例：Klarna（不是记忆 ROI 证据）

[LangChain 的 Klarna 客户案例](https://www.langchain.com/blog/customers-klarna)介绍其客服助手使用 LangGraph 与 LangSmith，并报告平均问题解决时间降低 80%。这是厂商发布的框架落地案例；来源未证明长期记忆导致该结果，不能把指标归因于记忆功能或泛化至其他业务。

## 商业产品能力：AWS AgentCore Memory

[AWS 官方文档](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-types.html)区分会话事件形式的短期记忆，与后台异步抽取、整合并可语义检索的长期记忆。文档中的购物客服是示例，并非已证实客户案例。文档说明 event metadata 不使用客户托管密钥加密，不应用于存储敏感内容；实际合规要求还应核查服务协议与完整安全文档。

## 终端产品能力：ChatGPT Memory

[OpenAI Memory FAQ](https://help.openai.com/en/articles/8590148-memory-faq)区分保存的记忆与引用聊天历史，并提供查看、管理与删除相关控制。删除聊天不一定同时删除已保存记忆：产品需要向用户清楚解释不同数据层的保留与删除行为。该 FAQ 不足以证明其底层具体存储结构，也不是独立性能评估。

## 产品能力：Claude 的客户端记忆工具

[Anthropic 官方文档](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)描述了一种**客户端执行**的记忆形态：模型请求文件读写删操作，应用在自己的存储上实现，`/memories` 只是映射到真实存储（如按用户目录或数据库键）的前缀。文档强调按需检索（just-in-time retrieval）以控制上下文，并要求把全部操作限制在该目录内以防路径穿越，同时标注该功能可满足零数据保留与 HIPAA 场景。

**能学什么**：把“模型提议、应用执行、存储归应用所有”作为默认边界，是一种降低供应商锁定的架构选择；也说明记忆安全责任实际上落在集成方。**不能推断什么**：文档属于产品能力说明，不包含效果基准，也不等于对任意实现的安全性背书。

## 面向生产的落地检查

- 为写入、检索、使用、修改和删除建立明确权限；优先在检索前应用租户与主体过滤。
- 明确用户可见的“为什么记住、记住什么、如何更正及删除”；向量索引、摘要、缓存和备份的删除时间分别说明。
- 将写入抽取、检索与生成串联追踪，记录版本和证据指针，日志遵守最小化和敏感数据保护。
- 设计弱依赖：记忆服务故障、写入异步未完成或历史记忆冲突时，系统仍可安全降级并避免编造。
- 用户或业务收益需通过对照组验证：例如完成率、重复询问率、纠错率、满意度和单次成本，不以 demo 或 benchmark 替代。
