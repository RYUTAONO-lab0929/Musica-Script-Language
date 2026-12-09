"""Request bodies. Unknown fields are rejected; there is no field for credentials."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from musicascript.agent.loop import MAX_ITERS_HARD

SampleRate = Literal[22050, 44100, 48000, 96000]
# "auto" is deliberately absent: a paid API is used only when the client names it.
ProviderName = Literal["rule-based", "claude-code", "anthropic", "openai"]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceBody(_Body):
    source: str


class RenderBody(_Body):
    source: str | None = None
    ir: dict[str, Any] | None = None
    sample_rate: SampleRate = 48000
    # IR with `plugin.*` devices (#48): when a plugin is unavailable, fail the job (default)
    # or substitute `synth.sine` / bypass the effect and report it, like
    # `musica render --plugin-fallback`. Plugins never run outside their confined worker.
    plugin_fallback: Literal["error", "standalone"] = "error"

    @model_validator(mode="after")
    def _one_input(self) -> RenderBody:
        if (self.source is None) == (self.ir is None):
            raise ValueError("give exactly one of 'source' or 'ir'")
        return self


class AnalyzeBody(_Body):
    job_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    file: str = Field(default="", max_length=200, description="job file; default: the mix")
    max_frames: int = Field(default=256, ge=8, le=1024)
    n_bands: int = Field(default=96, ge=8, le=256)


class ComposeBody(_Body):
    prompt: str = Field(min_length=1)
    provider: ProviderName = "rule-based"
    max_iters: int = Field(default=3, ge=1, le=MAX_ITERS_HARD)
    sample_rate: SampleRate = 48000
    # A reference dossier already in the local store (#157), by id only; never a path.
    dossier: str | None = Field(default=None, pattern=r"^dos-[0-9a-f]{16}$")
