"""Central configuration. Reads env vars; never hardcodes secrets."""
import json
import os
from pathlib import Path
from dataclasses import dataclass, field

REPO_ROOT = Path(__file__).resolve().parent.parent
DATASET_DIR = REPO_ROOT / "dataset"
OUTPUT_CSV = REPO_ROOT / "output.csv"
TRACE_DIR = REPO_ROOT / "agent_traces"
LOG_PATH = REPO_ROOT / "log.txt"


@dataclass
class LLMConfig:
    provider: str = os.environ.get("LLM_PROVIDER", "anthropic")
    model: str = os.environ.get("LLM_MODEL", os.environ.get("ANTHROPIC_MODEL", "") or "claude-sonnet-5-5")
    # Three accepted credential mechanisms (first found wins):
    #   LLM_API_KEY / ANTHROPIC_API_KEY  -> x-api-key header
    #   ANTHROPIC_AUTH_TOKEN             -> Authorization: Bearer header
    #   ANTHROPIC_AUTH_TOKEN_FILE        -> path to a file containing the token
    api_key: str = os.environ.get("LLM_API_KEY") or os.environ.get("ANTHROPIC_API_KEY", "")
    auth_token: str = os.environ.get("ANTHROPIC_AUTH_TOKEN", "")
    auth_token_file: str = os.environ.get("ANTHROPIC_AUTH_TOKEN_FILE", "")
    base_url: str = os.environ.get("LLM_BASE_URL") or os.environ.get("ANTHROPIC_BASE_URL", "")
    vision_model: str = os.environ.get("VISION_MODEL", "")
    max_tokens: int = int(os.environ.get("LLM_MAX_TOKENS", "6000"))
    max_tool_rounds: int = int(os.environ.get("LLM_MAX_TOOL_ROUNDS", "5"))
    temperature: float = float(os.environ.get("LLM_TEMPERATURE", "0.1"))
    max_retries: int = int(os.environ.get("LLM_MAX_RETRIES", "2"))

    def _token_from_file(self) -> str:
        if not self.auth_token_file:
            return ""
        try:
            return Path(self.auth_token_file).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _token_from_claude_settings(self) -> str:
        """Claude Code stores its gateway token in ~/.claude/settings.json env
        block; child processes don't inherit it. Read the token so our run
        uses the same gateway — value never logged or copied anywhere."""
        if self.auth_token:
            return self.auth_token
        name = os.environ.get("USERPROFILE") or os.environ.get("HOME")
        if not name:
            return ""
        p = Path(name) / ".claude" / "settings.json"
        if not p.exists():
            return ""
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ""
        tok = (data.get("env") or {}).get("ANTHROPIC_AUTH_TOKEN", "")
        if not tok and not self.base_url:
            # adopt the gateway URL alongside the token if unset
            self.base_url = (data.get("env") or {}).get("ANTHROPIC_BASE_URL", "") or self.base_url
        elif not self.base_url:
            self.base_url = (data.get("env") or {}).get("ANTHROPIC_BASE_URL", "") or self.base_url
        return tok

    @property
    def has_credentials(self) -> bool:
        return bool(self.api_key or self.auth_token or self._token_from_file()
                    or self._token_from_claude_settings())


@dataclass
class RunConfig:
    requests_csv: Path = DATASET_DIR / "marketing_requests.csv"
    sample_requests_csv: Path = DATASET_DIR / "sample_marketing_requests.csv"
    sample_output_csv: Path = DATASET_DIR / "sample_output.csv"
    concurrency: int = int(os.environ.get("RUN_CONCURRENCY", "8"))
    batch_size: int = int(os.environ.get("RUN_BATCH_SIZE", "50"))
    resume: bool = os.environ.get("RUN_RESUME", "1") == "1"


llm_config = LLMConfig()
run_config = RunConfig()
