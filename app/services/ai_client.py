"""Talking to the AI providers (Gemini, Groq) or to the offline mock.

No Flask imports: the settings arrive as a plain dataclass built from the config.

Rules this module keeps (see the step 4 brief):
- ONE function does the real HTTP call (http_post_json) and ONE function sleeps
  (sleep_for). Tests replace both, so they never touch the network or really wait.
- Retry on timeouts, connection errors, HTTP 429/408 and 5xx, with growing delays.
  Never retry 400/401/403/404 and other 4xx: go straight to the next provider.
- "Not valid JSON" and "the validator rejected it" count as a failed attempt.
- The whole job is limited by AI_TOTAL_BUDGET_SECONDS (all attempts, all providers).
- No secret in a log line, an exception message or a URL (the Gemini key goes in a
  header). No resume text and no model reply is ever logged.
"""
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.client import HTTPException

log = logging.getLogger(__name__)

# VERIFY against the official docs (model names change; the .env keys GEMINI_MODEL and
# GROQ_MODEL override these defaults without touching the code):
#   Gemini models + deprecations: https://ai.google.dev/gemini-api/docs/models
#                                 https://ai.google.dev/gemini-api/docs/deprecations
#   Groq models + deprecations:   https://console.groq.com/docs/models
#                                 https://console.groq.com/docs/deprecations
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash"   # VERIFY against the official docs
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"  # VERIFY against the official docs

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"  # VERIFY
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"  # VERIFY

REAL_PROVIDERS = ("gemini", "groq")
MOCK_PROVIDERS = ("mock", "mock_fail")

# Delimiters around untrusted text in the user prompt (see screening_service).
JOB_START = "<<<JOB_START>>>"
JOB_END = "<<<JOB_END>>>"
RESUME_START = "<<<RESUME_START>>>"
RESUME_END = "<<<RESUME_END>>>"

MAX_RETRY_AFTER_SECONDS = 20     # a provider can ask for a long wait; we never wait longer than this
MAX_REPLY_BYTES = 2 * 1024 * 1024
MAX_OUTPUT_TOKENS = 4096         # VERIFY: Gemini counts "thinking" tokens inside this limit
TEMPERATURE = 0.2
USER_AGENT = "SmartHire/1.0 (university project)"


# --- exceptions ---------------------------------------------------------------------------

class AIError(Exception):
    """Base class for everything this module raises on purpose."""


class AINotConfiguredError(AIError):
    """No usable provider: missing key, unknown provider name."""


class AIBadOutputError(AIError):
    """The model answered, but not with usable data. Messages never contain the reply."""


class AIAllProvidersFailedError(AIError):
    """Every provider failed (or the time budget ran out). `failures` holds one short,
    safe line per provider, for example 'gemini: HTTP 503 (3 attempts)'."""

    def __init__(self, failures, budget_exhausted=False, budget_seconds=None):
        self.failures = list(failures)
        self.budget_exhausted = bool(budget_exhausted)
        tried = "; ".join(self.failures) or "nothing"
        if self.budget_exhausted:
            seconds = f"{budget_seconds:g}s " if budget_seconds is not None else ""
            message = f"AI time budget of {seconds}used up. Tried: {tried}"
        else:
            message = f"All AI providers failed. {tried}"
        super().__init__(message)


class _AttemptFailed(Exception):
    """One failed attempt. Internal: turned into a short reason string."""

    def __init__(self, reason, retryable, retry_after=None):
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable
        self.retry_after = retry_after


# --- settings and results -----------------------------------------------------------------

def _number(value, default, cast, minimum):
    """A config value as a number. Unreadable gives the default, too small is raised
    to the minimum (so 'AI_MAX_ATTEMPTS=0' still means one attempt)."""
    try:
        if isinstance(value, bool) or value is None or str(value).strip() == "":
            return default
        number = cast(str(value).strip()) if isinstance(value, str) else cast(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if number != number:  # NaN
        return default
    return max(number, minimum)


def _text(value):
    return str(value).strip() if value is not None else ""


@dataclass(frozen=True)
class AISettings:
    provider: str = "auto"
    gemini_api_key: str = field(default="", repr=False)   # repr=False: a key never reaches a log
    groq_api_key: str = field(default="", repr=False)
    gemini_model: str = DEFAULT_GEMINI_MODEL
    groq_model: str = DEFAULT_GROQ_MODEL
    timeout_seconds: float = 20.0
    max_attempts: int = 3
    retry_base_seconds: float = 1.0
    total_budget_seconds: float = 90.0
    max_resume_chars: int = 12000

    @classmethod
    def from_config(cls, config):
        """Build the settings from a mapping (app.config or a plain dict)."""
        get = config.get
        return cls(
            provider=_text(get("AI_PROVIDER")).lower() or "auto",
            gemini_api_key=_text(get("GEMINI_API_KEY")),
            groq_api_key=_text(get("GROQ_API_KEY")),
            gemini_model=_text(get("GEMINI_MODEL")) or DEFAULT_GEMINI_MODEL,
            groq_model=_text(get("GROQ_MODEL")) or DEFAULT_GROQ_MODEL,
            timeout_seconds=_number(get("AI_TIMEOUT_SECONDS"), 20.0, float, 1.0),
            max_attempts=_number(get("AI_MAX_ATTEMPTS"), 3, int, 1),
            retry_base_seconds=_number(get("AI_RETRY_BASE_SECONDS"), 1.0, float, 0.0),
            total_budget_seconds=_number(get("AI_TOTAL_BUDGET_SECONDS"), 90.0, float, 1.0),
            max_resume_chars=_number(get("AI_MAX_RESUME_CHARS"), 12000, int, 500),
        )

    def key_for(self, provider):
        return self.gemini_api_key if provider == "gemini" else self.groq_api_key if provider == "groq" else ""

    def model_for(self, provider):
        return self.gemini_model if provider == "gemini" else self.groq_model if provider == "groq" else provider


@dataclass(frozen=True)
class AIResult:
    data: object      # the cleaned data (what the validator returned)
    provider: str     # who answered: gemini, groq or mock
    attempts: int     # attempt number that worked, counted inside that provider


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict     # header names in lower case
    body: str


@dataclass(frozen=True)
class PingResult:
    ok: bool
    model: str
    reason: str = ""
    seconds: float = 0.0


def provider_order(settings):
    """Which providers to try, in order. Raises AINotConfiguredError when none can be used.
    'auto' never falls back to the mock: the mock must be chosen on purpose."""
    provider = settings.provider
    if provider in MOCK_PROVIDERS:
        return [provider]
    if provider == "auto":
        order = [name for name in REAL_PROVIDERS if settings.key_for(name)]
        if not order:
            raise AINotConfiguredError(
                "AI is not configured: set GEMINI_API_KEY or GROQ_API_KEY in .env "
                "(or AI_PROVIDER=mock for the offline demo)."
            )
        return order
    if provider in REAL_PROVIDERS:
        if not settings.key_for(provider):
            raise AINotConfiguredError(
                f"AI is not configured: AI_PROVIDER={provider} but {provider.upper()}_API_KEY is empty."
            )
        return [provider]
    raise AINotConfiguredError(
        "AI is not configured: AI_PROVIDER must be auto, gemini, groq, mock or mock_fail."
    )


# --- the only real network code -----------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib would resend our key header to a redirect target. We never follow redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def sleep_for(seconds):
    """The only place that really waits. Tests replace it."""
    time.sleep(seconds)


def http_post_json(url, headers, payload, timeout):
    """POST `payload` as JSON and return an HttpResponse (any status, errors included).
    Network problems raise OSError/TimeoutError/http.client.HTTPException. Tests replace this."""
    if not str(url).startswith("https://"):
        raise ValueError("AI requests must use https")
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT, **headers},
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return _to_response(response.status, response.headers, response)
    except urllib.error.HTTPError as error:  # 3xx (not followed), 4xx and 5xx are answers, not exceptions
        try:
            return _to_response(error.code, error.headers, error)
        finally:
            error.close()


def _to_response(status, headers, stream):
    body = stream.read(MAX_REPLY_BYTES + 1)[:MAX_REPLY_BYTES].decode("utf-8", errors="replace")
    return HttpResponse(int(status), {k.lower(): v for k, v in headers.items()}, body)


# --- provider request and reply shapes ----------------------------------------------------

def _build_gemini(settings, system_prompt, user_prompt):
    """(url, headers, payload) for Gemini generateContent. The key goes in a header."""
    url = GEMINI_URL.format(model=urllib.parse.quote(settings.gemini_model, safe=""))
    headers = {"x-goog-api-key": settings.gemini_api_key}  # VERIFY header name
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",  # VERIFY: Gemini JSON mode
            "temperature": TEMPERATURE,
            "maxOutputTokens": MAX_OUTPUT_TOKENS,
        },
    }
    return url, headers, payload


def _build_groq(settings, system_prompt, user_prompt):
    """(url, headers, payload) for Groq's OpenAI-compatible chat endpoint."""
    headers = {"Authorization": "Bearer " + settings.groq_api_key}
    payload = {
        "model": settings.groq_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "response_format": {"type": "json_object"},  # VERIFY: Groq JSON mode (the prompt must say "JSON")
        "temperature": TEMPERATURE,
        "max_tokens": MAX_OUTPUT_TOKENS,             # VERIFY: some Groq models use max_completion_tokens
    }
    return GROQ_URL, headers, payload


def _extract_gemini_text(body):
    """The answer text of a Gemini reply. 'Thought' parts (the model's reasoning) are skipped."""
    try:
        candidates = body.get("candidates") if isinstance(body, dict) else None
        if not candidates:
            raise AIBadOutputError("Gemini returned no answer (empty or blocked)")
        parts = candidates[0].get("content", {}).get("parts") or []
        texts = [p["text"] for p in parts
                 if isinstance(p, dict) and isinstance(p.get("text"), str) and not p.get("thought")]
    except (AttributeError, KeyError, IndexError, TypeError):
        raise AIBadOutputError("Gemini reply has an unexpected shape") from None
    if not texts:
        raise AIBadOutputError("Gemini returned no text")
    return "".join(texts)


def _extract_groq_text(body):
    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise AIBadOutputError("Groq reply has an unexpected shape") from None
    if not isinstance(text, str):
        raise AIBadOutputError("Groq returned no text")
    return text


_PROVIDERS = {
    "gemini": (_build_gemini, _extract_gemini_text),
    "groq": (_build_groq, _extract_groq_text),
}

_FENCE = re.compile(r"^```[A-Za-z]*\s*(.*?)\s*```$", re.DOTALL)


def parse_model_json(text):
    """Model text -> Python data. Strips a ```json fence. Raises AIBadOutputError."""
    if not isinstance(text, str) or not text.strip():
        raise AIBadOutputError("model reply is empty")
    cleaned = text.strip()
    fenced = _FENCE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    if not cleaned:
        raise AIBadOutputError("model reply is empty")
    try:
        return json.loads(cleaned)
    except (ValueError, RecursionError):
        pass
    # Some models add a sentence around the object: try the part between the outer braces.
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if 0 <= start < end:
        try:
            return json.loads(cleaned[start:end + 1])
        except (ValueError, RecursionError):
            pass
    raise AIBadOutputError("model reply is not valid JSON")


# --- one attempt, and the retry loop ------------------------------------------------------

def _parse_retry_after(value):
    """Seconds from a Retry-After header, or None when absent or not a plain number."""
    try:
        seconds = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if seconds != seconds or seconds < 0 or seconds == float("inf"):
        return None
    return min(seconds, float(MAX_RETRY_AFTER_SECONDS))


def _status_failure(status, headers):
    retryable = status in (408, 429) or status >= 500
    retry_after = _parse_retry_after((headers or {}).get("retry-after")) if retryable else None
    return _AttemptFailed(f"HTTP {status}", retryable, retry_after)


def _call_real(provider, settings, system_prompt, user_prompt, validator, http, timeout):
    build, extract = _PROVIDERS[provider]
    url, headers, payload = build(settings, system_prompt, user_prompt)
    try:
        response = http(url, headers, payload, timeout)
    except TimeoutError:
        raise _AttemptFailed("timeout", True) from None
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), TimeoutError):
            raise _AttemptFailed("timeout", True) from None
        raise _AttemptFailed(f"connection error ({type(exc).__name__})", True) from None
    except (OSError, HTTPException) as exc:
        raise _AttemptFailed(f"connection error ({type(exc).__name__})", True) from None
    except ValueError:
        raise _AttemptFailed("request could not be sent", False) from None

    if not 200 <= response.status < 300:
        raise _status_failure(response.status, response.headers)
    try:
        body = json.loads(response.body)
    except (ValueError, RecursionError):
        raise _AttemptFailed("reply was not JSON", True) from None
    try:
        data = parse_model_json(extract(body))
        return validator(data) if validator else data
    except AIBadOutputError as exc:
        raise _AttemptFailed(f"bad output ({exc})", True) from None


def _call_mock(provider, user_prompt, validator, mock_context):
    if provider == "mock_fail":
        raise _AttemptFailed("simulated failure", True)
    task = mock_context.get("task") if isinstance(mock_context, dict) else None
    if task in ("interview_questions", "resume_feedback"):
        from app.services import ai_mocks

        data = ai_mocks.mock_task(task, mock_context)
    else:
        data = json.loads(json.dumps(mock_analysis(mock_context, user_prompt)))  # same path as a real reply
    try:
        return validator(data) if validator else data
    except AIBadOutputError as exc:
        raise _AttemptFailed(f"bad output ({exc})", True) from None


def _retry_delay(settings, attempt, retry_after):
    normal = float(settings.retry_base_seconds) * (2 ** (attempt - 1))   # 1, 2, 4 ...
    return max(normal, retry_after) if retry_after else normal


def ask_json(settings, system_prompt, user_prompt, validator=None, *, mock_context=None,
             log_ref="", http=None, sleep=None, clock=None):
    """Ask the configured provider(s) for a JSON object.

    `validator(data)` may raise AIBadOutputError (a failed attempt) and returns the cleaned
    data. `http`, `sleep` and `clock` default to the module functions (looked up at call
    time, so tests can replace them). Raises AINotConfiguredError or
    AIAllProvidersFailedError; returns an AIResult.
    """
    http = http or http_post_json
    sleep = sleep or sleep_for
    clock = clock or time.monotonic
    order = provider_order(settings)

    budget = float(settings.total_budget_seconds)
    deadline = clock() + budget
    failures = []

    for provider in order:
        reason = "no attempt made"
        attempts_made = 0
        for attempt in range(1, settings.max_attempts + 1):
            remaining = deadline - clock()
            if remaining <= 0:
                raise AIAllProvidersFailedError(failures, True, budget)
            timeout = min(float(settings.timeout_seconds), remaining)
            started = clock()
            attempts_made = attempt
            try:
                if provider in MOCK_PROVIDERS:
                    data = _call_mock(provider, user_prompt, validator, mock_context)
                else:
                    data = _call_real(provider, settings, system_prompt, user_prompt,
                                      validator, http, timeout)
            except _AttemptFailed as failure:
                reason = failure.reason
                log.warning("AI attempt failed %s provider=%s attempt=%s reason=%s duration=%.2fs",
                            log_ref, provider, attempt, reason, clock() - started)
                if not failure.retryable or attempt >= settings.max_attempts:
                    break
                delay = _retry_delay(settings, attempt, failure.retry_after)
                if clock() + delay >= deadline:
                    failures.append(f"{provider}: {reason} ({attempt} attempt{'s' if attempt != 1 else ''})")
                    raise AIAllProvidersFailedError(failures, True, budget)
                sleep(delay)
                continue
            log.info("AI attempt ok %s provider=%s attempt=%s duration=%.2fs",
                     log_ref, provider, attempt, clock() - started)
            return AIResult(data=data, provider=provider, attempts=attempt)
        failures.append(f"{provider}: {reason} ({attempts_made} attempt{'s' if attempts_made != 1 else ''})")

    raise AIAllProvidersFailedError(failures)


# --- "flask test-ai" ----------------------------------------------------------------------

_PING_SYSTEM = "You are a connection test. Reply with one JSON object and nothing else."
_PING_USER = 'Reply with exactly this JSON object: {"status": "ok"}'

_STATUS_HINTS = {
    400: "the request was refused, check the model name",
    401: "check the API key",
    403: "check the API key and that the key may use this model",
    404: "check the model name",
    429: "rate limit or free quota reached, wait and try again",
}


def ping(settings, provider, http=None):
    """One tiny request to one provider, no retries. Never raises, never includes the key."""
    http = http or http_post_json
    model = settings.model_for(provider)
    if provider not in REAL_PROVIDERS:
        return PingResult(False, model, "not a real provider")
    if not settings.key_for(provider):
        return PingResult(False, model, f"{provider.upper()}_API_KEY is empty")
    started = time.monotonic()
    try:
        _call_real(provider, settings, _PING_SYSTEM, _PING_USER, _require_object, http,
                   float(settings.timeout_seconds))
    except _AttemptFailed as failure:
        reason = failure.reason
        match = re.match(r"HTTP (\d+)$", reason)
        if match:
            code = int(match.group(1))
            hint = _STATUS_HINTS.get(code) or ("provider problem, try again later" if code >= 500 else "request refused")
            reason = f"{reason}: {hint}"
        return PingResult(False, model, reason, time.monotonic() - started)
    return PingResult(True, model, "", time.monotonic() - started)


def _require_object(data):
    if not isinstance(data, dict):
        raise AIBadOutputError("reply is not a JSON object")
    return data


# --- the offline mock provider ------------------------------------------------------------

_EVIDENCE_WORDS = ("project", "projects", "built", "developed", "designed", "implemented", "internship",
                   "intern", "deployed", "tested", "university", "degree", "bachelor", "master", "github")
_YEARS = re.compile(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\b", re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DEGREE = re.compile(r"\b(?:BS|BSc|B\.Sc|BA|BE|BEng|MS|MSc|M\.Sc|MA|MBA|PhD|Bachelor|Master|Diploma|Associate)\b")
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_SKILL_LINE = re.compile(r"^\s*skills?\s*:\s*(.+)$", re.IGNORECASE)


def _has_word(text, term):
    """Whole-word match, so 'SQL' does not match 'NoSQL' and 'Java' does not match 'JavaScript'."""
    pattern = r"(?<![A-Za-z0-9+#])" + re.escape(term) + r"(?![A-Za-z0-9+#])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _as_skill_list(value):
    if isinstance(value, str):
        value = re.split(r"[,;\n]+", value)
    if not isinstance(value, (list, tuple)):
        return []
    return [" ".join(str(item).split()) for item in value if item is not None and str(item).strip()]


def mock_analysis(context, fallback_text=""):
    """A deterministic fake analysis that depends on the resume and the job.

    `context` is {"resume": str, "required_skills": list, "min_experience": number}; any part
    may be missing. Counts required skills as whole words, so it is a keyword counter, not an
    AI: the pages say 'Demo analysis' when it was used."""
    context = context if isinstance(context, dict) else {}
    resume = context.get("resume")
    resume = resume if isinstance(resume, str) else str(fallback_text or "")
    required = _as_skill_list(context.get("required_skills"))
    try:
        minimum = max(float(context.get("min_experience") or 0), 0.0)
    except (TypeError, ValueError):
        minimum = 0.0

    matched = [s for s in required if _has_word(resume, s)]
    missing = [s for s in required if s not in matched]

    years_found = [float(m) for m in _YEARS.findall(resume)]
    years = max(years_found) if years_found else None
    evidence = sum(1 for word in _EVIDENCE_WORDS if _has_word(resume, word))

    skill_points = 70 * len(matched) / len(required) if required else 35
    if years is None:
        experience_points = 10 if minimum <= 0 else 0
    else:
        experience_points = 15 if years >= minimum else 15 * years / minimum
    evidence_points = min(15, 3 * evidence)
    score = int(round(skill_points + experience_points + evidence_points))
    score = max(0, min(100, score))

    lines = [" ".join(line.split()) for line in resume.splitlines() if line.strip()]
    email = _EMAIL.search(resume)
    skills = list(matched)
    for line in lines:
        found = _SKILL_LINE.match(line)
        if found:
            skills += [s for s in _as_skill_list(found.group(1)) if s.casefold() not in {k.casefold() for k in skills}]
    education = []
    for line in lines:
        if _DEGREE.search(line) and len(education) < 3:
            year = _YEAR.findall(line)
            degree = _YEAR.sub("", line).strip(" ,;-")
            education.append({"degree": degree[:120], "institution": "", "years": year[-1] if year else ""})

    strengths = []
    if matched:
        strengths.append(f"The resume shows {', '.join(matched)}, which the job asks for.")
    if years is not None:
        strengths.append(f"The resume mentions about {years:g} years of experience.")
    if evidence:
        strengths.append("The resume describes projects or work, not only a list of skills.")
    if not strengths:
        strengths.append("The resume does not show any of the required skills yet.")

    if required:
        explanation = (f"Demo analysis: the resume shows {len(matched)} of {len(required)} required skills. "
                       f"The score also counts the years of experience mentioned and words that point to real work. "
                       f"This is a keyword count, not a real AI.")
    else:
        explanation = ("Demo analysis: the job lists no required skills, so the score only counts experience "
                       "and words that point to real work. This is a keyword count, not a real AI.")

    return {
        "full_name": lines[0][:100] if lines else "",
        "contact": email.group(0) if email else "",
        "skills": skills[:50],
        "education": education,
        "experience": [],
        "experience_years": years,
        "projects": [],
        "match_score": score,
        "strengths": strengths,
        "missing_skills": missing,
        "explanation": explanation,
    }
