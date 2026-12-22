# Grok backend map (grok.com web app)

Mapped 2026-12-22 by running the Grok web app under browser automation on
Google Colab (Playwright/Chromium, network capture, unauthenticated) plus
static analysis of the 164 JS chunks served from `cdn.grok.com` (11 MB).
No credentials were used or recorded; endpoint shapes only.

## Android emulator on Colab: not viable (measured)

Colab CPU session: x86_64, 2 vCPU, 12 GB RAM, 108 GB disk — but **no
`/dev/kvm` and no `vmx`/`svm` flags**. The Grok Android app (`ai.x.grok`)
would run under pure software emulation (and its arm64 splits would need
binary translation), with Play Integrity / Google sign-in as further gates.
Browser automation is the working route on Colab: Chromium runs after
`playwright install --with-deps chromium` (the `--with-deps` apt step is
required; bare install fails on `libatk-1.0.so.0`).

## Transport shape

- Base: `https://grok.com`, JSON over HTTPS, cookie auth (`sso` JWT +
  `sso-rw`, `cf_clearance`).
- The `/rest/` API is gRPC-gateway style. Errors:
  `{"code": <grpc code>, "message": "...", "details": []}`.
  Unauthenticated: HTTP 401, code 16,
  `No credentials presented. [WKE=unauthenticated:no-credentials]`.
- Every `/rest/` request from the web client carries
  `x-xai-request-id: <uuid4>`. No `x-statsig-id` (or similar signature
  header) exists in the current bundles.
- Chat responses are **newline-delimited JSON** streams. Each line:
  `{"result": {"response": {...}, "conversation": {...}, "title": {...}}}`
  or `{"error": {...}}`. `result.response.token` is the text delta
  (`isThinking: true` marks thinking tokens);
  `result.response.modelResponse` carries `responseId`, `message`
  (full text), `sender`, `parentResponseId`, `thinkingTrace`, search
  results, etc. `result.conversation.conversationId` identifies the thread.
- Guest mode: the editor renders signed-out and
  `POST /rest/suggestions/stream` answers unauthenticated (NDJSON,
  `result.grokCompletion.text`), but submitting a prompt hits a sign-up
  wall — no guest chat completion call is made.

## Core endpoints (verified live unauthenticated, or from client serializers)

| Method | Path | Body / query | Notes |
|---|---|---|---|
| GET | `/api/auth/session` | — | `{"status": ...}`; 200 signed-out |
| POST | `/api/auth/oauth/id-token/nonce` | `{provider}` | `{nonce, lastLoggedInWith}` |
| GET | `/api/last-logged-in` | — | `{lastLoggedInWith}` |
| POST | `/rest/models` | `{locale}` | GET is 501; returns `models[]`, `unavailableModels[]`, `defaultFreeModel`, `defaultProModel`, `defaultAnonModel`, `defaultHeavyModel`, mode defaults |
| POST | `/rest/rate-limits` | `{modelName, requestKind?}` | `remainingQueries`, `windowSizeSeconds`, `waitTimeSeconds`, token limits |
| GET | `/rest/app-chat/conversations` | `pageSize, pageToken, searchQuery, workspaceId, filterIsStarred, kind, ...` | `{conversations[], nextPageToken}`; 401 signed-out |
| POST | `/rest/app-chat/conversations/new` | see below | create + first response, NDJSON stream; 401 signed-out |
| POST | `/rest/app-chat/conversations/{id}/responses` | see below | follow-up, NDJSON stream |
| GET | `/rest/app-chat/conversations/{id}` | `includeWorkspaces, rid` | single conversation |
| DELETE | `/rest/app-chat/conversations/{id}` | `deleteMedia` | |
| POST | `/rest/app-chat/conversations/{id}/load-responses` | `{responseIds}` | `{responses[]}` |
| GET | `/rest/user-settings` | — | POST to set |
| GET | `/rest/automations` | — | fired by home page even signed-out (401) |
| POST | `/rest/suggestions/stream` | `{query, acceptedTypes[{type, maxItems}], conversation?, userProfile?}` | works signed-out |

`POST /rest/app-chat/conversations/new` body fields (client serializer;
all optional except `message`/`modelName` in practice):
`systemPromptName, temporary, modelName, message, fileAttachments,
imageAttachments, disableSearch, enableImageGeneration, returnImageBytes,
returnRawGrokInXaiRequest, enableImageStreaming, imageGenerationCount,
forceConcise, toolOverrides, enableSideBySide, sendFinalMetadata,
customInstructions, customPersonality, deepsearchPreset, imageEditUri,
isReasoning, webpageUrls, imageEditUris, workspaceIds,
disableTextFollowUps, disableArtifact, responseMetadata,
disableArtifactDiff, doForceTriggerArtifact, isFromGrokFiles,
selectedFileTextContent(+Start/EndPosition), disableMemory,
forceSideBySide, modelsUserCanUse, modelMode, skipResponseCache,
isAsyncChat, enableNsfw, isKidsMode, supportedFastTools, isRegenRequest,
templateId, disableSelfHarmShortCircuit, collectionIds, connectorIds,
connectors, disabledConnectorIds, deviceEnvInfo, modelOverrideKey,
browserGeoLocation, disablePersonalization, modeId, enabledSkills,
imagineCanvasContext, linkQuery, mediaGenInput, kind, enableWatermark`.

Follow-up `POST .../responses` body is the same family plus
`parentResponseId, parentQuotedText, metadata, followUpType,
resumeResponseId, threadParentId, skipCancelCurrentInflightRequests`
(minus `temporary`).

## Full surface

521 distinct `/rest/` + `/api/` paths appear in the home-page bundles.
Largest groups: `/rest/media` 91, `/rest/app-chat` 79, `/rest/auth` 34,
`/rest/workspaces` 27, `/rest/connectors` 23, `/rest/voice` 22,
`/rest/grok-for-teams` 19, `/rest/app-deployer` 16, `/rest/github` 16,
`/rest/subscriptions` 16, `/rest/user-skills` 16, `/rest/agent-sandbox`
14, `/rest/tasks` 9, `/rest/automations` 8. The generated client in the
bundles names each operation (e.g. `chatCreateConversationAndRespond`,
`chatAddResponse`, `modelsGetModels`, `rateLimitsGetRateLimits`), so any
of these can be wired up the same way as the core set.

## What the CLI now does with this

`grok.py --http` talks to this backend directly (stdlib only, same cookie
auth as browser mode): `--models`, `--list`, `--rate-limits`, `--doctor`,
chat + multi-turn via `conversationId`/`parentResponseId` in the `-c`
state file, and `--import-cookies FILE` for a jar you export yourself
(Netscape/JSON/Cookie-header; stored mode-600). Errors are classified:
`auth-expired` (401), `bot-blocked` (403 + Cloudflare challenge),
`forbidden`, `rate-limited` (429), `not-found`.

**Authenticated leg VERIFIED live 2026-12-22** with a phone-extracted
`sso` session (WebAPI Chat app) driven from a Linux VM: `--doctor`
(session `authenticated`, defaultFreeModel `grok-3`), `--models`,
`--list`, `--rate-limits` (30/day window), temporary chat, persistent
chat + follow-up multi-turn recall all passed. Findings from that run:

- Chat **requires `modelMode`** (`MODEL_MODE_FAST` etc.). `modelName:
  "fast"` → `Model is not found` (code 7); `modelName: "grok-3"` alone →
  reply text `Invalid request. Please update your client.`
  `MODEL_MODE_AUTO` was also `Model is not found` for this account.
- The web client's defaults matter: `deviceEnvInfo`, 
  `enableImageGeneration/Streaming: true`, `imageGenerationCount: 2`,
  `enableSideBySide: true`.
- Stream shape differs by endpoint: new conversation wraps events in
  `result.response{...}` (+ `result.conversation`); follow-up is flat
  `result.{token, modelResponse, userResponse, isThinking}`.
- Chunked responses drop mid-read on some egress paths
  (`IncompleteRead`/`RemoteDisconnected`, ~50% on `/api/auth/session`
  from the test VM); the CLI retries with backoff.
- Phone-extracted cookies (no `cf_clearance`) work from VM egress —
  unlike the Gemini/Claude cookie-transfer failures.

Browser (DOM) mode remains available; `--http` is the verified path.

## Full action catalog (2026-12-23)

`catalog.json` + the generic dispatcher incorporate every mapped action:

- **284 web operations** with method/path/path-params/query-params and,
  where the serializer is inline, body fields — extracted from the
  generated REST client in 182 JS chunks (`tools/extract_catalog.py`).
  Methods: POST 133, GET 108, DELETE 29, PUT 10, PATCH 4.
- **274 further web paths** (media 91, auth 36, connectors 23, github 17,
  app-deployer 16, agent-sandbox 14, …) appear only in a route allowlist
  in the home bundles; their clients live in lazy chunks, so the method
  is not in the bundle evidence. They are callable via
  `call-path METHOD PATH` — live probes: `POST /rest/media/canvas/list`
  and `POST /rest/connectors/list-for-user` reach the backend
  (401/400), `GET` on the former is 501.
- CLI: `actions [--search X] [--method M]`, `call OPERATION
  [--param k=v] [--query k=v] [--body JSON|@file] [--yes]`,
  `call-path METHOD PATH …`, shortcuts `whoami/settings/automations/
  workspaces/assets/voices/subscriptions/usage/memory/suggestions`.
  Destructive operations (DELETE, delete/remove/revoke/…) require
  `--yes`. NDJSON stream operations return `stream_events`.

## Android app map (static, 2026-12-23)

Base APK `ai.x.grok` 1.2.66-release.00 (11266200), minSdk 32,
targetSdk 36, 58 MB, 7 dex files — static analysis only, never run.

- Transport is **gRPC (Square Wire + protobuf)**, not the web REST
  surface: **237 methods across 33 services** in `catalog.json`
  (`grok_api.Chat` 45, `grok_api.Media` 38, `auth_mgmt.AuthManagement`
  25, `grok_api_v2.WorkspaceRepository` 21, app-builder deployer 18,
  connectors 23, automations 11, …). The web `/rest/` API is the
  gRPC-gateway transcoding of the same services (operation names match:
  `chatCreateConversationAndRespond` ↔ `grok_api.Chat/
  CreateConversationAndRespond`).
- Auth: `accounts.x.ai` OAuth bearer (`OAuthBearerClient`; google / x /
  apple / email-password / android-restore-key), headers `x-xai-app`
  and `x-xai-request-id`; `MODEL_MODE_*` enum identical to web.
- Voice/media WebSockets: `wss://grok-v2.x.ai/ws/app_chat/stream_audio`,
  `wss://grok-v2.x.ai/ws/imagine/listen`, `wss://grok.com/ws/bot/`,
  `wss://grok.com/ws/mgw/`, `wss://grok.com/ws/v1/stt`.
- Hosts: `grok.com`, `accounts.x.ai`, `grok-v2.x.ai`, `cdn.x.ai`,
  `assets.x.ai`, `mcp-sandbox.grokusercontent.com`.
- `python grok.py app [--search X]` lists the app gRPC surface.
  The CLI drives the web transcoding of these actions; speaking raw
  gRPC/protobuf from the CLI is not implemented (no proto schemas).

## Deep test (2026-12-23)

- Mock-dispatch of **all 284 catalog operations**: method + substituted
  path verified per operation (`test_catalog.py`); suite 24/24 with
  `test_grok_http.py`, also green in a fresh home directory.
- Live unauthenticated boundary across groups (conversations, settings,
  automations, workspaces, voices, subscriptions, usage): all classify
  `auth-expired` (401 code 16), no crashes; guest `suggestions` returns
  real completions; destructive gate and missing-param errors verified.
- Authenticated deep test of the new dispatcher still needs a fresh
  `sso` jar (the 2026-12-22 jar was deleted after verification).
- Authenticated dispatcher deep test 2026-12-23 (fresh phone sso jar,
  deleted after): doctor authenticated; whoami/settings/automations/
  workspaces/assets/voices/subscriptions/usage/models/rate-limits/
  conversation list/media-canvas-list all OK; temporary chat exact;
  create→get→delete throwaway conversation OK. Two server-side 500s
  (code 13): `chatGetMemory` ("Failed to get memory", also with
  `{"conversationIds":[]}`) and `chatGetConversationStarters`
  (database error creating starters) — requests reach the backend,
  failures are upstream, not CLI payload errors.
- Multi-turn / media / extraction deep test 2026-12-23 (fresh jar,
  deleted after): 3-turn recall chain 3/3 exact (store → recall →
  arithmetic on stored value), conversation then deleted;
  `chatLoadResponses` extraction OK. **Image generation GREEN** via
  chat stream: `cardAttachment` events carry `jsonData` with
  `image_chunk{imageUrl (relative), progress, mimeType, imageModel:
  imagine_x_1}`, 1024×1024; final chunk progress=100; download at
  `https://assets.x.ai/<imageUrl>` with session cookies (verified
  106,888-byte JPEG, visually correct). `extract_media()` added to
  the CLI. Note: prompt phrasing matters — "Generate an image of…"
  returned an empty stream once; "Draw a…" generated reliably.
  `MODEL_MODE_IMAGINE` is Model-not-found on this account; use FAST.
  **Video generation plan-blocked**: quota `video720p available:
  false, remainingQueries: 0` (maxVideoDurationSeconds 15); chat
  reply states video isn't available on the current plan.
