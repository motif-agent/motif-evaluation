# Traces from real frameworks

Each framework ran one agent with a `refund(order, amount)` tool against a local server that answered like the OpenAI, Anthropic or Gemini API with fixed replies. No real model was called. `*.ok.jsonl` is a refund that worked; in `*.err.jsonl` the tool raised `TimeoutError`. Made in December 2026.

Changed after export: stack traces and local paths were removed, and the caller's own `request` span was removed from the Mastra traces, which start a trace of their own.

| File | Framework | Instrumentation |
|---|---|---|
| `ag2` | AG2 1.4.4 | built in |
| `agno_openinference` | Agno 3.3.5 | openinference-instrumentation-agno 1.2.9 |
| `anthropic_openinference` | Anthropic SDK 2.24.0 | openinference-instrumentation-anthropic 3.4.3 |
| `autogen` | AutoGen 0.7.5 | built in |
| `beeai_openinference` | BeeAI 0.1.87 | openinference-instrumentation-beeai 0.1.43 |
| `claude_agent_sdk_openinference` | Claude Agent SDK 0.2.202 | openinference-instrumentation-claude-agent-sdk 0.1.36 |
| `crewai_openinference` | CrewAI 1.15.54 | openinference-instrumentation-crewai 1.1.34 |
| `crewai_traceloop` | CrewAI 1.15.54 | opentelemetry-instrumentation-crewai 0.64.2 |
| `dspy_openinference` | DSPy 3.5.1 | openinference-instrumentation-dspy 0.1.62 |
| `google_adk` | Google ADK 2.17.1 | built in |
| `google_adk_1` | Google ADK 1.40.0 | built in |
| `google_adk_openinference` | Google ADK 2.17.1 | openinference-instrumentation-google-adk 1.1.13 |
| `haystack` | Haystack 3.6.0 | opentelemetry-haystack 2.0.0 |
| `haystack_openinference` | Haystack 3.6.0 | openinference-instrumentation-haystack 0.1.60 |
| `langchain_openinference` | LangChain / LangGraph 1.7.1 | openinference-instrumentation-langchain 0.1.94 |
| `langchain_traceloop` | LangChain / LangGraph 1.7.1 | opentelemetry-instrumentation-langchain 0.64.2 |
| `llama_index_openinference` | LlamaIndex 0.14.26 | openinference-instrumentation-llama-index 4.7.15 |
| `llama_index_traceloop` | LlamaIndex 0.14.26 | opentelemetry-instrumentation-llamaindex 0.64.2 |
| `mastra` | Mastra 1.91.0 (TypeScript) | @mastra/otel-exporter 1.7.1 |
| `microsoft_agent_framework` | Microsoft Agent Framework 1.29.0 | built in |
| `openai_agents_js` | OpenAI Agents 0.25.0 (TypeScript) | @arizeai/openinference-instrumentation-openai-agents 0.4.4 |
| `openai_agents_openinference` | OpenAI Agents 0.29.0 | openinference-instrumentation-openai-agents 2.9.4 |
| `openai_agents_traceloop` | OpenAI Agents 0.29.0 | opentelemetry-instrumentation-openai-agents 0.64.2 |
| `openai_sdk` | OpenAI SDK 3.74.1 | opentelemetry-instrumentation-openai-v2 2.3b0 |
| `pydantic_ai` | Pydantic AI 2.83.0 | built in |
| `semantic_kernel` | Semantic Kernel 1.48.0 | built in |
| `smolagents_openinference` | smolagents 1.26.1 | openinference-instrumentation-smolagents 0.1.57 |
| `strands` | Strands Agents 1.70.0 | built in |
| `vercel_ai` | Vercel AI SDK 7.1.18 (TypeScript) | @ai-sdk/otel 1.0.209 |
