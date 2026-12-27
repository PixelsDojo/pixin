# Pixin's free model providers

Seven providers, all on their free plans. A provider whose key variable is not set is quietly skipped (the log says so; nothing breaks).
Gemini stays in this list so the key variable is recognised. Pixin does not use Gemini for chat, writing or checking. When GEMINI_API_KEY is set, Gemini is used only to fetch a public YouTube AMA transcript. Hugging Face is not used.
Order, limits and where to sign up are below. **Read "How sure are these numbers" first.**

## How sure are these numbers

The provider documentation sites could not be opened from the build session (their hosts were blocked), so every figure below comes
from search-result excerpts of the official pages plus third-party pages that mirror them. Where sources disagree it says so.
Free tiers change often: the real limits for your own account are always on the provider's console / limits page.

| Provider | Hermes v0.22.5 support | Base URL | How sure |
|---|---|---|---|
| NVIDIA (build.nvidia.com) | built in (`nvidia`) | `https://integrate.api.nvidia.com/v1` | URL confirmed by forum posts; **no official free-tier page found**, limit from user reports |
| Mistral | **custom OpenAI-compatible** (Hermes only uses Mistral for speech) | `https://api.mistral.ai/v1` | URL from a third-party list; 1 request/s and 500,000 tokens/min are from Mistral's own help centre; the monthly figure is third-party |
| Gemini | built in (`gemini`) | `https://generativelanguage.googleapis.com/v1beta` | limits vary by model and change; sources disagree |
| Cerebras | **custom OpenAI-compatible** | `https://api.cerebras.ai/v1` | URL not confirmed by the search results (it is the address Cerebras is known to use); **the permanent free tier appears to be gone** |
| Cloudflare Workers AI | **custom OpenAI-compatible** | `https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1` | URL confirmed in Cloudflare's own docs; 10,000 neurons/day from third-party pages |
| OpenRouter | built in (`openrouter`) | `https://openrouter.ai/api/v1` | consistent across sources |
| Groq | **custom OpenAI-compatible** | `https://api.groq.com/openai/v1` | per-model table from a page that read Groq's; older sites say 14,400 requests/day |

Checked inside the pinned image (not from the web): all four new providers resolve as custom OpenAI-compatible providers, and Hermes fills
`${CLOUDFLARE_ACCOUNT_ID}` into the Cloudflare address from the environment (the account id is never written into config.yaml).

## Free limits

| Provider | Requests | Tokens | Resets | Notes for Pixin (his prompt is about 5,700 tokens per call) |
|---|---|---|---|---|
| NVIDIA | about 40 / minute | 1,000 inference credits on a free developer account | not stated | strongest models; the 40/min cap is the one that bites |
| Mistral | 1 / second | 500,000 / minute; about 1 billion / month | monthly | the most generous; needs a phone number and agreement to let Mistral train on your data |
| Gemini | about 5-15 / minute; 20-1,500 / day depending on model | about 250,000 / minute | midnight Pacific | per project, not per key |
| Cerebras | trial: 5 / minute | trial: 30,000-60,000 / minute per model; 1,000,000 / day | daily | one-time trial credit after adding a payment method; older free tier was 30 requests/minute |
| Cloudflare | none stated | 10,000 "neurons" / day, shared by all models | 00:00 UTC | no card needed; neurons are not tokens (a call with a 5,700-token prompt costs a few dozen) |
| OpenRouter | 20 / minute on `:free` models | none stated | daily | 50 requests/day, or 1,000/day once you have bought $10 of credit at any time |
| Groq | 30 / minute, 1,000 / day (per model) | 8,000 / minute, 200,000 / day | daily | **8,000 tokens/minute is barely more than one Pixin call**: the reason Groq was running out |

## The order (fixed, not newest-first)

1. **The strong models** (6 of 6 on the hard canary, and they call Pixin's tools by their exact names), in this provider order:
   NVIDIA → Mistral → Gemini → Cerebras → Cloudflare → OpenRouter → Groq.
   NVIDIA's strongest working model is the primary. Then the best strong model of each other provider in that order, then the second best of each.
2. **Then the fast ones** (good but not top marks), quickest first, across providers.
3. **Last of all**: any model that invents tool names.

The chain holds up to 8 models (`PIXIN_CHAIN_MAX`). The provider order is the `priority` number of each entry in `pixin/providers.json`; change it there.

Why this order: NVIDIA first is the owner's choice. Mistral and Gemini come next because their token allowances can carry a 5,700-token prompt. Cerebras and Cloudflare follow.
OpenRouter's free models are capped at 50 requests/day. Groq's 8,000 tokens/minute cannot sustain Pixin's prompt, so it is last.

How it behaves: Hermes uses the chain from the top. On a 429 or a daily limit it moves to the next model, parks the limited one until the provider's own reset time
(60 seconds at the least, longer on repeated limits), and goes back to the top when the limit has reset. The gate proves this with a stand-in provider.

The probe only **confirms the known-good models** on every pass (one cheap call for the best of them, the full test once a day).
New models are tried at most **once a week** per provider, or at once when a provider has no known-good model, or when you set `PIXIN_RUN_ONCE=probe`.
Models that are "not served for this key", need another API, or are refused by the free plan are skipped for a week.
Gemini: agents and non-chat models (deep-research, antigravity, agent, tts, image, live) are never asked; flash-lite is tried first, then flash, then the rest, at most 4 candidates.
Cloudflare: a model the free plan refuses (HTTP 403, error 5035, "not available on the Workers Free plan") is skipped for a week after that one refusal; after 2 of one publisher's models are
refused, all of that publisher's models are skipped for a week; smaller models are tried first and a pass stops after 2 refusals, so refused models cannot use up the daily budget.
The website's own probe of the same keys is reused through the wiki door, so Pixin mostly tests tool calls.

## Removed: GitHub Models

GitHub closed GitHub Models to new customers on 16 June 2026 and retired it on 30 July 2026 (GitHub's changelog); `models.github.ai` no longer answers with model data. It was removed from Pixin completely, including its token variable: if you added a GitHub token variable on the pixin service for it, you can delete it.

## Railway variables (pixin service only; never Shared Variables)

| Variable | Where to get it |
|---|---|
| `NVIDIA_API_KEY` | https://build.nvidia.com (sign in, open a model, "Get API Key") |
| `MISTRAL_API_KEY` | https://console.mistral.ai/api-keys (free "Experiment" plan) |
| `GEMINI_API_KEY` | https://aistudio.google.com/apikey |
| `CEREBRAS_API_KEY` | https://cloud.cerebras.ai (API Keys) |
| `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` | https://dash.cloudflare.com: AI → Workers AI → "Use REST API": create a token from the "Workers AI" template; the Account ID is on the same page. **Both are needed.** |
| `OPENROUTER_API_KEY` | https://openrouter.ai/settings/keys (use a key with no credit, or $10 once for 1,000 requests/day) |
| `GROQ_API_KEY` | https://console.groq.com/keys |

Keep every account on its free plan (no card where the provider lets you): the probe and the chain only ever ask models a provider offers to the free plan, but a provider
cannot stop a paid account from being charged if you later upgrade it.
