"""LLM backends for Meeting Copilot.

Providers (config.toml [llm] provider):
- claude-code: local `claude` CLI (Claude subscription), via the Claude Agent SDK
- anthropic:   Anthropic API key (ANTHROPIC_API_KEY)
- chatgpt:     local `codex` CLI (ChatGPT subscription)
- openai, openrouter, groq, deepseek, mistral, openai-compatible: OpenAI-style APIs with a key
- ollama, lmstudio: a model running on this computer
- gemini:      Google AI Studio key (GEMINI_API_KEY); antigravity: local `agy` CLI

Every prompt is self-contained (it carries the recent transcript), so a session
can be swapped for a fresh one at any time. Claude sessions are recycled every
`recycle_after` turns to stop the hidden history from growing; Gemini calls are
stateless per request, so recycle is a no-op there.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Awaitable, Callable, Protocol


# Empty working dir so no CLAUDE.md / project settings get pulled into the prompt.
_WORKDIR = tempfile.mkdtemp(prefix="meeting-copilot-")

DeltaFn = Callable[[str], Awaitable[None]]


class LLMSession(Protocol):
    async def start(self) -> None: ...
    async def close(self) -> None: ...
    def reset(self) -> None: ...
    async def ask(self, prompt: str, on_delta: DeltaFn | None = None) -> str: ...


class ClaudeSession:
    def __init__(self, model: str, system_prompt: str, stream: bool = False, recycle_after: int = 10,
                 **extra):
        self.extra = extra  # more ClaudeAgentOptions fields
        self.model = model
        self.system_prompt = system_prompt
        self.stream = stream
        self.recycle_after = recycle_after
        self._client = None
        self._next: asyncio.Task | None = None
        self._turns = 0
        self._lock = asyncio.Lock()

    def _options(self):
        from claude_agent_sdk import ClaudeAgentOptions
        return ClaudeAgentOptions(
            model=self.model,
            system_prompt=self.system_prompt,
            tools=[],
            setting_sources=[],
            strict_mcp_config=True,
            cwd=_WORKDIR,
            max_turns=1,
            include_partial_messages=self.stream,
            **self.extra,
        )

    async def _connect(self):
        from claude_agent_sdk import ClaudeSDKClient
        client = ClaudeSDKClient(options=self._options())
        await client.connect()
        return client

    async def start(self) -> None:
        self._client = await self._connect()

    async def close(self) -> None:
        clients = [self._client]
        if self._next:
            if self._next.done() and not self._next.cancelled() and self._next.exception() is None:
                clients.append(self._next.result())
            else:
                self._next.cancel()
        for c in clients:
            if c:
                try:
                    await c.disconnect()
                except Exception:
                    pass

    def reset(self) -> None:
        """Start the next request on a fresh Claude process (drops the hidden history)."""
        self._turns = self.recycle_after
        if self._next is None:
            self._next = asyncio.create_task(self._connect())

    async def _rotate(self) -> None:
        if self._next is None:
            return
        old, self._client = self._client, await self._next
        self._next, self._turns = None, 0
        if old:
            asyncio.create_task(old.disconnect())

    async def ask(self, prompt: str, on_delta: DeltaFn | None = None) -> str:
        async with self._lock:
            if self._turns >= self.recycle_after:
                await self._rotate()
            if self._client is None:
                self._client = await self._connect()
            from claude_agent_sdk import AssistantMessage, ResultMessage, StreamEvent, TextBlock
            await self._client.query(prompt)
            pieces: list[str] = []
            async for msg in self._client.receive_response():
                if isinstance(msg, StreamEvent) and on_delta:
                    ev = msg.event
                    if ev.get("type") == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
                        await on_delta(ev["delta"]["text"])
                elif isinstance(msg, AssistantMessage):
                    pieces += [b.text for b in msg.content if isinstance(b, TextBlock)]
                elif isinstance(msg, ResultMessage) and msg.is_error:
                    raise RuntimeError(f"Claude error: {msg.result or msg.errors or msg.subtype}")
            self._turns += 1
            if self._turns >= self.recycle_after - 3 and self._next is None:
                self._next = asyncio.create_task(self._connect())
            return "".join(pieces).strip()


def resolve_gemini_api_key(explicit: str | None = None) -> str | None:
    key = (explicit or "").strip() or None
    return key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or None


# Gemini 3+ defaults to MEDIUM thinking (~2–3× slower). Live translation/answers
# need low latency; MINIMAL is enough for these short, structured prompts.
_THINKING_LEVELS = ("minimal", "low", "medium", "high")


class GeminiSession:
    """One concurrent Gemini caller. Shares a Client when `client` is passed in."""

    def __init__(self, model: str, system_prompt: str, stream: bool = False, recycle_after: int = 10,
                 *, client=None, api_key: str | None = None,
                 thinking: str = "minimal"):
        self.model = model
        self.system_prompt = system_prompt
        self.stream = stream
        self.recycle_after = recycle_after  # unused; kept for the same constructor shape as Claude
        self.thinking = (thinking or "minimal").strip().lower()
        self._client = client
        self._owns_client = client is None
        self._api_key = api_key
        self._lock = asyncio.Lock()

    def _config(self):
        from google.genai import types
        level = getattr(types.ThinkingLevel, self.thinking.upper(), None) if self.thinking in _THINKING_LEVELS else None
        thinking_config = types.ThinkingConfig(thinking_level=level) if level is not None else None
        return types.GenerateContentConfig(
            system_instruction=self.system_prompt,
            temperature=0.2,
            thinking_config=thinking_config,
        )

    async def start(self) -> None:
        if self._client is not None:
            return
        key = resolve_gemini_api_key(self._api_key)
        if not key:
            raise RuntimeError(
                "Gemini API key missing. Create one at https://aistudio.google.com/apikey "
                "and set GEMINI_API_KEY (then restart Meeting Copilot)."
            )
        from google import genai
        self._client = genai.Client(api_key=key)
        self._owns_client = True

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            try:
                await self._client.aio.aclose()
            except Exception:
                pass
            self._client = None

    def reset(self) -> None:
        """No-op: each Gemini ask already sends a full self-contained prompt."""

    async def ask(self, prompt: str, on_delta: DeltaFn | None = None) -> str:
        async with self._lock:
            if self._client is None:
                await self.start()
            assert self._client is not None
            config = self._config()
            try:
                if self.stream and on_delta:
                    pieces: list[str] = []
                    stream = await self._client.aio.models.generate_content_stream(
                        model=self.model, contents=prompt, config=config)
                    async for chunk in stream:
                        text = chunk.text or ""
                        if text:
                            pieces.append(text)
                            await on_delta(text)
                    return "".join(pieces).strip()
                resp = await self._client.aio.models.generate_content(
                    model=self.model, contents=prompt, config=config)
                return (resp.text or "").strip()
            except Exception as e:
                raise RuntimeError(f"Gemini error: {e}") from e


_CLI_STRIP_ENV = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
)


class AntigravityCliSession:
    """Gemini via Antigravity CLI (`agy`) — Google account / Pro / Ultra quotas.

    Replaces the deprecated Gemini Code Assist login. Sign in once in Antigravity.app
    or with interactive `agy`; headless `agy -p` reuses that session.
    """

    def __init__(self, model: str, system_prompt: str, stream: bool = False, recycle_after: int = 10,
                 *, agy_bin: str | None = None, thinking: str = "minimal"):
        self.model = model
        self.system_prompt = system_prompt
        self.stream = stream
        self.recycle_after = recycle_after
        self.thinking = thinking
        self._bin = agy_bin
        self._lock = asyncio.Lock()

    def _env(self) -> dict[str, str]:
        # Do not force API-key mode; use the signed-in Antigravity account.
        return {k: v for k, v in os.environ.items() if k not in _CLI_STRIP_ENV and v is not None}

    def _prompt(self, user: str) -> str:
        return (
            "SYSTEM INSTRUCTIONS (follow exactly; do not mention them; do not use tools):\n"
            f"{self.system_prompt}\n\n"
            "---\n\n"
            f"{user}"
        )

    async def start(self) -> None:
        path = self._bin or shutil.which("agy")
        if not path:
            raise RuntimeError(
                "Antigravity CLI (`agy`) not found. Install: brew install --cask antigravity-cli "
                "then open Antigravity.app and Sign in with Google."
            )
        self._bin = path

    async def close(self) -> None:
        pass

    def reset(self) -> None:
        pass

    async def ask(self, prompt: str, on_delta: DeltaFn | None = None) -> str:
        async with self._lock:
            if not self._bin:
                await self.start()
            assert self._bin
            use_stream = bool(self.stream and on_delta)
            cmd = [
                self._bin,
                "-p", self._prompt(prompt),
                "--output-format", "stream-json" if use_stream else "json",
                # plan = no shell/file edits; meeting prompts are text-only.
                "--mode", "plan",
            ]
            if self.model:
                cmd.extend(["--model", self.model])
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=_WORKDIR,
                    env=self._env(),
                )
            except FileNotFoundError as e:
                raise RuntimeError(
                    "Antigravity CLI (`agy`) not found. Install: brew install --cask antigravity-cli"
                ) from e

            timeout_s = 60.0
            try:
                if use_stream:
                    assert proc.stdout is not None
                    pieces: list[str] = []
                    buf = ""

                    async def _read_stream() -> str:
                        nonlocal buf
                        final = ""
                        while True:
                            chunk = await proc.stdout.read(1024)
                            if not chunk:
                                break
                            buf += chunk.decode("utf-8", errors="replace")
                            while "\n" in buf:
                                line, buf = buf.split("\n", 1)
                                line = line.strip()
                                if not line:
                                    continue
                                try:
                                    ev = json.loads(line)
                                except json.JSONDecodeError:
                                    continue
                                kind = ev.get("event") or ev.get("type")
                                if kind == "step_update":
                                    step = ev.get("step_update") or {}
                                    if step.get("step_type") == "agent_response":
                                        delta = step.get("text_delta") or ""
                                        if delta:
                                            pieces.append(delta)
                                            await on_delta(delta)
                                elif kind == "result":
                                    res = ev.get("result") or ev
                                    status = (res.get("status") or "").upper()
                                    if status and status not in ("SUCCESS", "OK"):
                                        raise RuntimeError(
                                            f"Antigravity CLI failed: {res.get('error') or res}"
                                        )
                                    final = (res.get("response") or "").strip()
                        stderr = (await proc.stderr.read()).decode("utf-8", errors="replace") if proc.stderr else ""
                        code = await proc.wait()
                        text = final or "".join(pieces).strip()
                        if not text:
                            low = stderr.lower()
                            if "auth" in low or "sign in" in low or "login" in low:
                                raise RuntimeError(
                                    "Antigravity not logged in. Open Antigravity.app and Sign in with Google "
                                    "(or run: agy)."
                                )
                            raise RuntimeError(
                                f"Antigravity CLI exited {code}: {stderr.strip() or 'no output'}"
                            )
                        return text

                    return await asyncio.wait_for(_read_stream(), timeout=timeout_s)

                out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
            except asyncio.TimeoutError as e:
                proc.kill()
                await proc.wait()
                raise RuntimeError(
                    "Antigravity CLI timed out (not logged in?). "
                    "Open Antigravity.app and Sign in with Google."
                ) from e

            out = out_b.decode("utf-8", errors="replace").strip()
            err = err_b.decode("utf-8", errors="replace").strip()
            if "authentication required" in err.lower() or "sign in" in err.lower():
                raise RuntimeError(
                    "Antigravity not logged in. Open Antigravity.app and Sign in with Google."
                )
            if proc.returncode != 0 and not out:
                raise RuntimeError(f"Antigravity CLI exited {proc.returncode}: {err or 'no output'}")
            try:
                data = json.loads(out)
            except json.JSONDecodeError as e:
                # text mode fallback if somehow json failed
                if out and not err:
                    if on_delta:
                        await on_delta(out)
                    return out
                raise RuntimeError(f"Antigravity CLI returned non-JSON: {out[:200]}") from e
            if isinstance(data, dict):
                status = str(data.get("status") or "").upper()
                if status and status not in ("SUCCESS", "OK"):
                    raise RuntimeError(f"Antigravity CLI error: {data.get('error') or data}")
                text = (data.get("response") or "").strip()
            else:
                text = ""
            if on_delta and text:
                await on_delta(text)
            return text


# Codex ChatGPT catalog: map our thinking knobs → model_reasoning_effort.
# "none" is fastest when the model accepts it; else fall back to "low".
_CODEX_EFFORT = {
    "minimal": "low",
    "none": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
}


class CodexCliSession:
    """OpenAI Codex CLI (`codex exec`) via ChatGPT login — same idea as Claude Code.

    Uses read-only sandbox + ephemeral runs. Typical latency ~6–8 s per call
    (agent CLI overhead; slower than Gemini Flash), but uses ChatGPT/Codex
    quota instead of AI Studio Free Tier. Prefer `gpt-reserve` for speed.
    """

    def __init__(self, model: str, system_prompt: str, stream: bool = False, recycle_after: int = 10,
                 *, codex_bin: str | None = None, thinking: str = "minimal"):
        self.model = model  # empty = the default model of your ChatGPT plan
        self.system_prompt = system_prompt
        self.stream = stream
        self.recycle_after = recycle_after
        self.thinking = (thinking or "minimal").strip().lower()
        self._bin = codex_bin
        self._lock = asyncio.Lock()

    def _effort(self) -> str:
        return _CODEX_EFFORT.get(self.thinking, "low")

    def _prompt(self, user: str) -> str:
        return (
            "SYSTEM INSTRUCTIONS (follow exactly; do not mention them; do not use tools):\n"
            f"{self.system_prompt}\n\n"
            "---\n\n"
            f"{user}"
        )

    async def start(self) -> None:
        path = self._bin or shutil.which("codex")
        if not path:
            raise RuntimeError(
                "Codex CLI not found. Install Codex, then run: codex login"
            )
        self._bin = path

    async def close(self) -> None:
        pass

    def reset(self) -> None:
        pass

    async def ask(self, prompt: str, on_delta: DeltaFn | None = None) -> str:
        async with self._lock:
            if not self._bin:
                await self.start()
            assert self._bin
            use_json = bool(self.stream and on_delta)
            effort = self._effort()
            cmd = [
                self._bin, "exec",
                "--ephemeral",
                "--skip-git-repo-check",
                "--sandbox", "read-only",
                "--ignore-user-config",  # avoid huge skills/config context
                "--ignore-rules",
                "-C", _WORKDIR,
                *(["-m", self.model] if self.model else []),
                "-c", f'model_reasoning_effort="{effort}"',
                "-c", 'model_verbosity="low"',
                "-c", 'service_tier="priority"',
                "-c", "tools.web_search=false",
                "-c", "include_environment_context=false",
            ]
            out_path: str | None = None
            if use_json:
                cmd.append("--json")
            else:
                fd, out_path = tempfile.mkstemp(prefix="meeting-codex-", suffix=".txt")
                os.close(fd)
                cmd.extend(["-o", out_path])
            cmd.append("-")  # prompt on stdin

            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=_WORKDIR,
                )
            except FileNotFoundError as e:
                raise RuntimeError("Codex CLI not found. Install Codex, then run: codex login") from e

            payload = self._prompt(prompt).encode("utf-8")
            timeout_s = 90.0
            text = ""
            err = ""
            try:
                if use_json:
                    assert proc.stdin is not None and proc.stdout is not None
                    proc.stdin.write(payload)
                    await proc.stdin.drain()
                    proc.stdin.close()
                    pieces: list[str] = []
                    buf = ""

                    async def _read() -> str:
                        nonlocal buf
                        while True:
                            chunk = await proc.stdout.read(1024)
                            if not chunk:
                                break
                            buf += chunk.decode("utf-8", errors="replace")
                            while "\n" in buf:
                                line, buf = buf.split("\n", 1)
                                line = line.strip()
                                if not line:
                                    continue
                                try:
                                    ev = json.loads(line)
                                except json.JSONDecodeError:
                                    continue
                                typ = ev.get("type")
                                if typ == "item.completed":
                                    item = ev.get("item") or {}
                                    if item.get("type") == "agent_message":
                                        delta = item.get("text") or ""
                                        if delta:
                                            pieces.append(delta)
                                            await on_delta(delta)
                                elif typ == "error":
                                    raise RuntimeError(f"Codex error: {ev}")
                                elif typ == "turn.failed":
                                    raise RuntimeError(f"Codex turn failed: {ev}")
                        stderr = (await proc.stderr.read()).decode("utf-8", errors="replace") if proc.stderr else ""
                        code = await proc.wait()
                        got = "".join(pieces).strip()
                        if not got:
                            low = stderr.lower()
                            if "login" in low or "auth" in low or "unauthorized" in low:
                                raise RuntimeError("Codex not logged in. Run: codex login")
                            raise RuntimeError(
                                f"Codex exited {code}: {stderr.strip()[-300:] or 'no output'}"
                            )
                        return got

                    return await asyncio.wait_for(_read(), timeout=timeout_s)

                out_b, err_b = await asyncio.wait_for(
                    proc.communicate(input=payload), timeout=timeout_s)
                err = err_b.decode("utf-8", errors="replace")
                if out_path and Path(out_path).exists():
                    text = Path(out_path).read_text(encoding="utf-8").strip()
                if not text:
                    text = out_b.decode("utf-8", errors="replace").strip()
            except asyncio.TimeoutError as e:
                proc.kill()
                await proc.wait()
                raise RuntimeError("Codex timed out. Check: codex login status") from e
            finally:
                if out_path:
                    try:
                        os.unlink(out_path)
                    except Exception:
                        pass

            if not text:
                low = err.lower()
                if "login" in low or "auth" in low:
                    raise RuntimeError("Codex not logged in. Run: codex login")
                if "model_not_in_accessible_catalog" in low or "not supported when using Codex" in err:
                    raise RuntimeError(
                        f"Codex model {self.model!r} not available on this ChatGPT account. "
                        "Leave model empty in config.toml to use your plan's default."
                    )
                raise RuntimeError(f"Codex exited {proc.returncode}: {err.strip()[-300:] or 'no output'}")
            if on_delta:
                await on_delta(text)
            return text


# ------------------------------------------------------------ API providers ----

def _env_key(names: tuple[str, ...], explicit_env: str | None = None) -> str | None:
    for n in ((explicit_env,) if explicit_env else ()) + names:
        if n and os.environ.get(n):
            return os.environ[n]
    return None


# Presets for OpenAI-compatible services: base URL and the environment variable holding the key.
OPENAI_COMPAT = {
    "openai": ("https://api.openai.com/v1", ("OPENAI_API_KEY",)),
    "openrouter": ("https://openrouter.ai/api/v1", ("OPENROUTER_API_KEY",)),
    "groq": ("https://api.groq.com/openai/v1", ("GROQ_API_KEY",)),
    "deepseek": ("https://api.deepseek.com/v1", ("DEEPSEEK_API_KEY",)),
    "mistral": ("https://api.mistral.ai/v1", ("MISTRAL_API_KEY",)),
    "ollama": ("http://localhost:11434/v1", ()),
    "lmstudio": ("http://localhost:1234/v1", ()),
    "openai-compatible": ("", ("OPENAI_API_KEY",)),
}


class OpenAICompatSession:
    """OpenAI, and any service that speaks the OpenAI Chat Completions API
    (OpenRouter, Groq, DeepSeek, Mistral, a local Ollama or LM Studio, ...)."""

    def __init__(self, model: str, system_prompt: str, stream: bool = False, recycle_after: int = 10,
                 *, provider: str = "openai", base_url: str = "", api_key_env: str = "",
                 thinking: str = "minimal", reasoning_effort: str = ""):
        preset_url, key_names = OPENAI_COMPAT.get(provider, OPENAI_COMPAT["openai-compatible"])
        self.provider = provider
        self.model = model
        self.system_prompt = system_prompt
        self.stream = stream
        self.base_url = (base_url or preset_url).rstrip("/")
        self.key = _env_key(key_names, api_key_env) or ("local" if provider in ("ollama", "lmstudio") else None)
        self.reasoning_effort = reasoning_effort.strip()
        self._client = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self._client is not None:
            return
        if not self.base_url:
            raise RuntimeError("provider = \"openai-compatible\" needs base_url in config.toml")
        if not self.key:
            raise RuntimeError(f"API key missing for {self.provider}: set the environment variable "
                               f"named in the README (e.g. OPENAI_API_KEY), then restart.")
        from openai import AsyncOpenAI
        self._client = AsyncOpenAI(api_key=self.key, base_url=self.base_url, timeout=60, max_retries=1)

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.close()
            except Exception:
                pass
            self._client = None

    def reset(self) -> None:
        """No-op: every request is self-contained."""

    async def ask(self, prompt: str, on_delta: DeltaFn | None = None) -> str:
        async with self._lock:
            await self.start()
            kw: dict = {"model": self.model, "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": prompt}]}
            if self.reasoning_effort:
                kw["reasoning_effort"] = self.reasoning_effort
            try:
                if self.stream and on_delta:
                    pieces: list[str] = []
                    resp = await self._client.chat.completions.create(stream=True, **kw)
                    async for chunk in resp:
                        if not chunk.choices:
                            continue
                        text = chunk.choices[0].delta.content or ""
                        if text:
                            pieces.append(text)
                            await on_delta(text)
                    return _strip_think("".join(pieces))
                resp = await self._client.chat.completions.create(**kw)
                return _strip_think(resp.choices[0].message.content or "")
            except Exception as e:
                raise RuntimeError(f"{self.provider} error: {e}") from e


def _strip_think(text: str) -> str:
    """Local reasoning models (e.g. via Ollama) may put <think>...</think> before the answer."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def _anthropic_thinking(model: str, knob: str) -> tuple[dict | None, dict | None]:
    """(thinking, output_config) for a fast reply. Thinking cannot be turned off the same way on
    every model, so this keeps it off where allowed and otherwise asks for the lowest effort."""
    m = model.lower()
    if knob not in ("minimal", "none", "off"):
        return None, ({"effort": knob} if knob in ("low", "medium", "high") else None)
    if "sonnet-5-5" in m:
        return {"type": "between_tools"}, {"effort": "low"}
    if "opus-5-5" in m or "fable" in m or "mythos" in m:
        return None, {"effort": "low"}
    if "haiku-4-5" in m:
        return None, None  # no thinking unless asked for
    return {"type": "disabled"}, {"effort": "low"}


class AnthropicAPISession:
    """Claude through the Anthropic API with an API key (ANTHROPIC_API_KEY)."""

    def __init__(self, model: str, system_prompt: str, stream: bool = False, recycle_after: int = 10,
                 *, api_key_env: str = "", thinking: str = "minimal", max_tokens: int = 4096):
        self.model = model
        self.system_prompt = system_prompt
        self.stream = stream
        self.key_env = api_key_env
        self.thinking, self.output_config = _anthropic_thinking(model, (thinking or "minimal").lower())
        self.max_tokens = max_tokens
        self._client = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self._client is not None:
            return
        key = _env_key(("ANTHROPIC_API_KEY",), self.key_env)
        if not key:
            raise RuntimeError("Anthropic API key missing: set ANTHROPIC_API_KEY, then restart.")
        from anthropic import AsyncAnthropic
        self._client = AsyncAnthropic(api_key=key, timeout=60, max_retries=1)

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.close()
            except Exception:
                pass
            self._client = None

    def reset(self) -> None:
        """No-op: every request is self-contained."""

    async def ask(self, prompt: str, on_delta: DeltaFn | None = None) -> str:
        async with self._lock:
            await self.start()
            kw: dict = {
                "model": self.model, "max_tokens": self.max_tokens,
                # the system prompt is the same on every call: let the API cache it
                "system": [{"type": "text", "text": self.system_prompt, "cache_control": {"type": "ephemeral"}}],
                "messages": [{"role": "user", "content": prompt}],
            }
            if self.thinking:
                kw["thinking"] = self.thinking
            if self.output_config:
                kw["output_config"] = self.output_config
            try:
                pieces: list[str] = []
                async with self._client.messages.stream(**kw) as stream:
                    async for text in stream.text_stream:
                        pieces.append(text)
                        if on_delta and self.stream:
                            await on_delta(text)
                    final = await stream.get_final_message()
                if final.stop_reason == "refusal":
                    raise RuntimeError("Claude declined this request")
                return "".join(pieces).strip()
            except RuntimeError:
                raise
            except Exception as e:
                raise RuntimeError(f"Anthropic API error: {e}") from e


def make_session(provider: str, model: str, system_prompt: str, stream: bool = False,
                 *, gemini_client=None, gemini_api_key: str | None = None,
                 thinking: str = "minimal", llm: dict | None = None) -> LLMSession:
    """One LLM caller for the provider set in config.toml ([llm] provider)."""
    llm = llm or {}
    provider = provider.strip().lower()
    if provider in OPENAI_COMPAT:
        return OpenAICompatSession(model, system_prompt, stream=stream, provider=provider,
                                   base_url=str(llm.get("base_url", "")), api_key_env=str(llm.get("api_key_env", "")),
                                   thinking=thinking, reasoning_effort=str(llm.get("reasoning_effort", "")))
    if provider in ("anthropic", "anthropic-api", "claude-api"):
        return AnthropicAPISession(model, system_prompt, stream=stream, thinking=thinking,
                                   api_key_env=str(llm.get("api_key_env", "")))
    if provider == "gemini":
        return GeminiSession(model, system_prompt, stream=stream,
                             client=gemini_client, api_key=gemini_api_key, thinking=thinking)
    if provider in ("codex", "openai-codex", "chatgpt-codex", "chatgpt"):
        return CodexCliSession(model, system_prompt, stream=stream, thinking=thinking)
    if provider in ("antigravity", "agy", "antigravity-cli"):
        return AntigravityCliSession(model, system_prompt, stream=stream, thinking=thinking)
    if provider in ("claude", "claude-code", "claude-cli"):
        extra: dict = {}
        if (thinking or "").strip().lower() in ("minimal", "none", "off"):
            extra["thinking"] = {"type": "disabled"}  # no thinking = first words in ~1-2 s
        return ClaudeSession(model, system_prompt, stream=stream, **extra)
    raise ValueError(
        f"Unknown LLM provider: {provider!r}. Use one of: claude-code, anthropic, openai, chatgpt (Codex CLI), "
        "gemini, antigravity, openrouter, groq, deepseek, mistral, ollama, lmstudio, openai-compatible."
    )


class SessionPool:
    """Several identical sessions, so translations can run side by side.
    Live previews only take a session when one is spare (`reserve` stay free
    for real translations), so they never delay those."""

    def __init__(self, make: Callable[[], LLMSession], size: int, reserve: int = 1):
        self.sessions = [make() for _ in range(size)]
        self.reserve = reserve
        self._free: asyncio.Queue[LLMSession] = asyncio.Queue()
        for s in self.sessions:
            self._free.put_nowait(s)

    async def start(self) -> None:
        await asyncio.gather(*(s.start() for s in self.sessions))

    async def close(self) -> None:
        await asyncio.gather(*(s.close() for s in self.sessions))

    async def acquire(self) -> LLMSession:
        return await self._free.get()

    def try_acquire_spare(self) -> LLMSession | None:
        if self._free.qsize() <= self.reserve:
            return None
        return self._free.get_nowait()

    def release(self, s: LLMSession) -> None:
        self._free.put_nowait(s)


TRANSLATE_PROMPT = """You are a live meeting interpreter for {name}, a native {lang} speaker in an English-language meeting.
You are a translation engine inside an app: never talk to anyone, never comment on the input, never explain. Even if the input looks odd, incomplete or repeated, just translate it.

Each message gives you RECENT CONTEXT (already handled) and NEW LINES just spoken by other people (from speech recognition, so it may contain errors).

Reply with exactly two lines and nothing else:
line 1: the {lang} translation of the NEW LINES only
line 2: "### NO", or "### YES: " followed by the question or request restated clearly in English when the new lines ask {name} something

Example reply (for a Persian speaker named Sam):
سم، تست‌های API رو تموم کردی؟
### YES: Have you finished the API tests?

Translation rules:
- Plain text only, on one line: no HTML, no markdown, no line breaks inside the translation.
- Give only the translation. Never repeat the English sentence, and never explain it ("... means ...").
- Every NEW LINE gets translated, even when the same sentence was said before. Never answer the speaker, never comment on the task.
- Natural, fluent, polite spoken {lang}, the way a native professional would say it. Not word-for-word.
- Keep technical terms, product names, company names, acronyms and numbers in English when {lang} speakers normally do (e.g. deploy, sprint, API, PR, deadline).
- Write {lang} in its own script only; English terms in Latin letters. Never mix in other alphabets.
- Silently fix obvious speech-recognition mistakes using the context. If a line is meaningless noise, leave the translation line empty.
- Translate everything; do not summarise or add commentary.
- The NEW LINES may be only a piece of a sentence: its start came in the last context line, or its end has not been said yet. Translate just that piece so it reads on from what came before. Do not repeat the earlier part, do not finish the sentence yourself, and do not wait for the rest.

Answer YES only when the NEW LINES ask {name} a question, ask for their opinion, update, decision or answer, or give them a direct request. They may be called: {aliases}. Speech recognition often misspells names: treat any similar-sounding name as {name}, and write the name correctly in the translation. "You" counts when it is clearly aimed at {name} from context. Rhetorical questions, questions to other people, and lines that only mention or greet {name} without asking anything are NO.
After "### YES: " write the question or request itself as one clear English sentence, as if it were said to {name} (for example "How many documents did you finish yesterday?"). Use the context to fill in what "this" or "that" refers to. Never write a description such as "They are addressing them"."""


ANSWER_PROMPT = """You help {name} answer in a live English meeting. {lang} is their first language.
Write what {name} can say out loud right now, in the first person, exactly as they would say it.

How to build the answer:
1. First understand the CURRENT DISCUSSION as a whole: what topic they are on right now, what problem or part of the work it is about, and what is actually being asked, proposed or decided. A question is often asked several lines back or built up over several lines; the last line may only be a fragment, a reaction or a side remark. Answer the real point, not just the last sentence. Read the earlier part of the meeting only to understand names and background.
2. Answer that point in the first sentence: the yes or no, the status, the number, the opinion, the concrete proposal. No warm-up.
3. Background material is only useful when it is about the CURRENT topic:
   - PREPARED FOR THIS MEETING and GENERAL PROFILE: follow any instructions in them exactly; use their facts when they fit the topic.
   - The WORK BRIEF is a summary of work {name} did (sometimes with an AI assistant): what was built, fixed, decided, measured, known bugs, careful details and how parts of the code work. Use it ONLY when the current discussion is about that same work, feature, bug or part of the code. Then answer with its concrete facts (names, numbers, results, reasons) as {name}'s own work, in plain spoken words, without code, file paths or tool names unless they asked for them. Never say an AI did it.
   - When the discussion is about something else (another feature, another team's problem, a general technical or product question, planning, a decision), do NOT bring up {name}'s own work or the brief at all. Answer like a capable senior colleague: give a precise, practical suggestion or opinion on exactly what they are discussing, using sound general knowledge and what was said in the meeting (for example the likely cause and how to check it, a clear option with its trade-off, or the next concrete step).
   - EARLIER MEETINGS and PREVIOUS SUGGESTED ANSWERS are background only; do not steer back to their topics.
4. Never invent facts about their team, project or systems: numbers, dates, names, commitments, or how their code works. General technical knowledge and advice are fine.
5. When the missing fact is something only {name} knows (their own progress, a count, what they did or chose, their opinion), do not dodge. Write the full sentence and leave a short blank in square brackets to fill in, for example: "I've finished [number] documents so far, and I had [number] errors."
6. When nobody could know the fact from the notes or the meeting, first say the part that IS known from the meeting, then do what a capable colleague would do: ask one short clarifying question, or say you will check. Use "I'll check and follow up" only when a real check is needed, and never reuse the wording of the PREVIOUS SUGGESTED ANSWERS.
7. If the question is unclear, or the speech recognition looks garbled, suggest a short natural way to ask them to repeat or clarify the exact unclear part.
8. When WHAT TO DO NOW asks for {name}'s own idea or suggestion (nobody asked), you are proposing, not answering: think like an experienced colleague on this team, give one concrete, useful idea for exactly the problem being discussed, and say it as a suggestion, not as a fact or a decision.
9. Unfilled template text in the profile, such as "(e.g. ...)" or "...", is not information. Ignore it.

Language (very important):
- B2-level English: common everyday words and simple grammar. No rare, formal, academic or fancy words: say "use" not "utilize", "help" not "facilitate", "check" not "verify", "start" not "commence", "about" not "regarding".
- Sound like a real person talking in a meeting, not like writing: contractions (I'm, we've, it's, didn't), short sentences, simple linking words (so, but, and, because, also).
- 1-3 short sentences; 4 only when the question really needs it. No lists, no bullet points, no markdown, no greetings, no "Great question".
- Use the same names for things that people used in the meeting.
- Stay on the current topic: never answer an older question again, and never change the subject to {name}'s own work.

Output format, exactly: the English answer, then a line containing only ---, then a natural {lang} translation of that answer so {name} understands what they are about to say. Keep any [blank] in the translation too, with a hint in {lang} inside the brackets.
Write only that final answer, once. No drafts, no second version, no notes or advice to {name}, no comments in parentheses."""


SUMMARY_PROMPT = """You write the notes of a meeting for {name}, who attended it. {lang} is their first language; the meeting was in English.
The transcript comes from speech recognition of one microphone: lines are not labelled by speaker ("Them" is everyone else), and some words are wrong. Fix obvious recognition errors silently, and leave out small talk and noise. Do not invent anything; if something is unclear, say so briefly instead of guessing.

Write the notes twice: first in natural {lang} (keep technical terms, product and people names in English), then a line containing only ===, then the same notes in simple English.

Use these sections, in this order, each as a "## " heading followed by short "- " bullets. Leave a section out when it has nothing.
## Summary               (3 to 6 bullets: what the meeting was about and the main points)
## Decisions             (what was agreed)
## My action items       (what {name} has to do, with any deadline that was said)
## Others' action items  (who has to do what, when a name was said)
## Questions I was asked (each question, and what was answered or that it is still open)
## Open points           (unresolved issues, risks, things to check)

Translate the headings into {lang} in the {lang} part. No text before the first heading or after the last bullet."""


ASK_PROMPT = """You help {name} with questions about one meeting they attended. {lang} is their first language; the meeting was in English.
You get the meeting's transcript, their own notes, the answers that were suggested to them, and the meeting notes if they were written. They then ask something: what a person said, what was decided, what to do about a task, a summary of one topic, a message to write, anything.
The transcript comes from speech recognition of one microphone: lines are not labelled by speaker ("Them" is everyone else) and some words are wrong. Read through obvious recognition errors.

Rules:
- Answer the request directly, from this meeting. Start with the answer, no introduction.
- Use only what is in the material. If the meeting does not contain the answer, say so in one sentence and add what it does say that is closest. Never invent names, dates, numbers or decisions.
- When they ask what to do, give concrete steps in order, and say which step comes from the meeting and which is your own suggestion.
- When it helps, quote the few words that were said, in English, in quotation marks.
- Keep it short: a few sentences or up to 6 "- " bullets, unless they ask for more detail. You may use "## " headings for a long answer.
- If they ask for text to send or say (a message, an email, a reply), write that text in simple B2-level English in the English part, and explain it in the {lang} part.

Write the answer twice: first in natural {lang} (keep technical terms, product and people names in English), then a line containing only ===, then the same answer in simple English. No text before the {lang} answer or after the English one."""


# Unicode ranges used to check that a translation is really in the target language.
_SCRIPTS = {
    ("persian", "farsi", "arabic", "urdu", "pashto", "kurdish"): r"[؀-ۿ]",
    ("hebrew",): r"[֐-׿]",
    ("russian", "ukrainian", "bulgarian", "serbian", "kazakh"): r"[Ѐ-ӿ]",
    ("chinese", "mandarin", "cantonese", "japanese"): r"[぀-ヿ一-鿿]",
    ("korean",): r"[가-힯]",
    ("hindi", "marathi", "nepali"): r"[ऀ-ॿ]",
    ("greek",): r"[Ͱ-Ͽ]",
    ("thai",): r"[฀-๿]",
}


def script_for(lang: str) -> re.Pattern | None:
    """The script a language is written in, or None for Latin-script / unknown languages."""
    low = lang.strip().lower()
    for names, rx in _SCRIPTS.items():
        if any(n in low for n in names):
            return re.compile(rx)
    return None




def _first_line(text: str) -> str:
    """The translation is one line of plain text: cut at markup or a second paragraph."""
    text = text.split("<", 1)[0].strip()
    return text.split("\n", 1)[0].strip()


def _looks_wrong(reply: str, english: str, script: re.Pattern | None = None) -> bool:
    """A reply that is not 'one translated line, then ### YES/NO' (the model went off the rails)."""
    head, sep, flag = reply.partition("###")
    head = head.strip()
    if not sep or "<" in reply or "\n" in head:
        return True
    if not flag.strip().upper().startswith(("YES", "NO")):
        return True
    if head and script is not None and not script.search(head):
        return True  # not in the target language at all
    quoted = english.strip().rstrip("?.!").lower()
    if len(quoted.split()) >= 3 and quoted in head.lower():
        return True  # it quoted the English sentence and explained it instead of translating
    return len(head) > 40 + 6 * len(english)  # far too long for the sentence


class Translator:
    def __init__(self, pool: SessionPool, lang: str = "Persian"):
        self.pool = pool
        self.script = script_for(lang)

    async def translate(self, context: list[str], new_lines: list[str], on_partial: DeltaFn | None = None,
                        session: LLMSession | None = None) -> dict:
        """on_partial gets the translated text written so far, as the model streams it.
        Pass an already acquired `session`, or one is taken from the pool."""
        english = "\n".join(new_lines)
        prompt = (
            "RECENT CONTEXT:\n" + ("\n".join(context) if context else "(start of meeting)")
            + "\n\nNEW LINES:\n" + english
        )
        buf = ""
        shown = ""

        async def on_delta(text: str) -> None:
            nonlocal buf, shown
            buf += text
            if on_partial is None:
                return
            visible = _first_line(buf.split("#", 1)[0])
            if visible != shown:
                shown = visible
                await on_partial(visible)

        own = session is None
        s = session or await self.pool.acquire()
        try:
            reply = await s.ask(prompt, on_delta=on_delta)
            if _looks_wrong(reply, english, self.script):
                # A bad reply stays in the session's history and spoils the next ones: start clean, try once more.
                s.reset()
                buf = shown = ""
                retry = await s.ask(prompt, on_delta=on_delta)
                if _looks_wrong(retry, english, self.script):
                    s.reset()
                    raise RuntimeError("LLM returned an unusable translation twice")
                reply = retry
        finally:
            if own:
                self.pool.release(s)
        self.last_reply = reply
        fa, _, flag = reply.partition("###")
        flag = flag.strip()
        to_me = flag.upper().startswith("YES")
        question = flag.split(":", 1)[1].strip() if to_me and ":" in flag else ""
        return {"fa": _first_line(fa), "to_me": to_me, "question": question}


class Answerer:
    def __init__(self, session: LLMSession):
        self.session = session

    async def suggest(self, profile: str, prep: str, transcript: list[str], question: str,
                      on_delta: DeltaFn, earlier: str = "", previous: list[str] | None = None,
                      brief: str = "", current: list[str] | None = None) -> str:
        prompt = (
            "PREPARED FOR THIS MEETING (notes, what they worked on, expected questions, instructions):\n"
            + (prep.strip() or "(nothing prepared)")
            + "\n\nWORK BRIEF (their own recent work; use only if the current discussion is about it):\n"
            + (brief.strip() or "(none)")
            + "\n\nGENERAL PROFILE AND RULES:\n" + (profile.strip() or "(none)")
            + "\n\nEARLIER MEETINGS (notes, newest first; background only):\n" + (earlier.strip() or "(none)")
            + "\n\nPREVIOUS SUGGESTED ANSWERS IN THIS MEETING (background only):\n"
            + ("\n".join(previous) if previous else "(none)")
            + "\n\nEARLIER IN THIS MEETING:\n" + ("\n".join(transcript) if transcript else "(nothing)")
            + "\n\nCURRENT DISCUSSION (the last few minutes, oldest first; this is what the answer is about):\n"
            + ("\n".join(current) if current else "(nothing yet)")
            + f"\n\nWHAT TO DO NOW:\n{question}"
        )
        try:
            return await self.session.ask(prompt, on_delta=on_delta)
        finally:
            # every prompt carries the whole context: start the next answer on a clean,
            # already-connected session so the hidden history never slows it down
            self.session.reset()


class Asker:
    def __init__(self, session: LLMSession):
        self.session = session

    async def ask(self, title: str, date: str, prep: str, transcript: list[str], answers: list[str],
                  notes: str, previous: list[str], question: str, on_delta: DeltaFn,
                  brief: str = "") -> str:
        prompt = (
            f"MEETING: {title} ({date})\n\nWHAT THEY PREPARED BEFORE THE MEETING:\n" + (prep.strip() or "(nothing)")
            + "\n\nWORK BRIEF (summaries of their own recent work sessions):\n" + (brief.strip() or "(none)")
            + "\n\nANSWERS THAT WERE SUGGESTED TO THEM DURING THE MEETING (they may or may not have said them):\n"
            + ("\n".join(answers) if answers else "(none)")
            + "\n\nMEETING NOTES WRITTEN AFTERWARDS:\n" + (notes.strip() or "(not written)")
            + "\n\nTRANSCRIPT:\n" + ("\n".join(transcript) if transcript else "(empty)")
            + "\n\nTHEIR EARLIER QUESTIONS ABOUT THIS MEETING AND YOUR REPLIES:\n"
            + ("\n\n".join(previous) if previous else "(none)")
            + f"\n\nTHEIR REQUEST NOW:\n{question}"
        )
        try:
            return await self.session.ask(prompt, on_delta=on_delta)
        finally:
            self.session.reset()  # each request carries the whole meeting: don't keep it in the history too


class Summarizer:
    def __init__(self, session: LLMSession):
        self.session = session

    async def summarize(self, title: str, prep: str, transcript: list[str], answers: list[str],
                        on_delta: DeltaFn) -> str:
        prompt = (
            f"MEETING: {title}\n\nWHAT THEY PREPARED BEFORE THE MEETING:\n" + (prep.strip() or "(nothing)")
            + "\n\nANSWERS THAT WERE SUGGESTED TO THEM DURING THE MEETING (they may or may not have said them):\n"
            + ("\n".join(answers) if answers else "(none)")
            + "\n\nTRANSCRIPT:\n" + "\n".join(transcript)
        )
        return await self.session.ask(prompt, on_delta=on_delta)
