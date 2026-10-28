# Coherent Hub: A local hub for hybrid LLM management
`Coherent_Hub` is an LLM server that aims to act as a point of convergence for local and cloud models.

Nothing out of the ordinary.

For the time being, a LiteLLM + Ollama docker container with some pre-configured providers:
- Cloud:
    - via Cline Pass: 
        - kimi-k3: architect & full repo context. 
        - deepseek-v4-pro: architect & complex algorithmic logic. 
        - qwen3.8-max: heavy-duty coder & complex agentic loops.
        - qwen3.7-plus: balanced coder standard daily tasks.
        - deepseek-v4.1-flash: ligth model for quick iteration & file maintainance.
    - via Google AI Studio
        - gemini-3.5-flash: architect & full repo context.
        - gemini-3.5-flash-lite: heavy-duty coder with relatively fast iteration ability
- Local:
  - qwen2.5:14b: small generalist model for assistive tasks (note. does not integrate well with typical agentic tools).
  - qwen2.5-coder:14b: local coder model for simple assistive tasks (note. does not integrate well with typical agentic tools).
  - deepseek-coder-v2:16b: backup for other small local models (note. does not integrate well with typical agentic tools).
  - It has not been possible to test larger local models due to hardware limitations. 
