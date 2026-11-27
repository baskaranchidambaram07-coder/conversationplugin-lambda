# Voice (M11): design and exploration

Status: built on `module/m11-voice` on 19 November 2026 (pull requests 141 to 144) and merged into `develop` the same day. It answers M11-T1 (the provider path) and records how M11-T2 to T5 were built. Research on browsers and speech services was done on 19 November 2026; facts that could not be confirmed are marked.

**The Lambda build (27 November):** listening no longer passes through the gateway, because a Lambda function cannot hold a socket open. The gateway signs a link, and the visitor's browser sends its audio straight to the speech service (`lambda-plan.md`, section 3.2). Sections 2 to 8 and 10 describe that. The comparison in 4.3 and the task list in 9 stay as they were written.

**Your decisions (19 November):**
- Build tasks 1 to 3, with AWS (Transcribe and Polly) as dev's speech service in `us-east-1`. Production's provider is decided later.
- Languages: English by default. Administrators choose more, each language opening onto its regions, each region with a checkbox.

## 1. What the visitor gets

- **Dictation.** A microphone button in the composer. The visitor speaks, the words appear in the question box as they speak, and they press Send as usual. This is M11-T2: the visitor confirms before anything is sent.
- **Voice conversation.** A second button starts a hands-free loop:
  - The visitor speaks, and the question is sent when they stop.
  - The answer appears in the chat as text, and is read aloud sentence by sentence as it streams.
  - When the reading ends, the chat listens again.
  - Play, pause and stop are always on screen (M11-T3). A tap stops the reading at once.
- **Text always.** Every spoken question and answer is also in the chat as text, so nothing is available only by voice. Every voice control works by keyboard.

## 2. What shapes the design

| Fact | Consequence |
|---|---|
| PF takes and returns text only; it has no speech service (confirmed by you, 19 November). | Speech-to-text runs before PF and text-to-speech after it, outside PF. Our gateway sits between them already: it signs the visitor's way to speech-to-text, and calls text-to-speech itself. |
| PF takes 2 to 5 seconds to its first word. Short answers arrive all at once; long ones stream at about 260 characters a second (`pf-capability-sheet.md` section 6). | PF's wait is most of the delay, and nothing we build shortens it. We keep our own share small and make the wait audible. PF streams about 17 times faster than speech (about 15 characters a second), so once the first sentence is ready, reading never runs dry. |
| Nothing about PF reaches the browser (R13). | Unchanged. The visitor's audio goes from the browser to the speech service, at an address our gateway signs: it names the speech service and nothing of PF. Spoken answers come from our gateway. |
| A Lambda function serves one request at a time and cannot hold a socket open (`lambda-plan.md`, L1). | The gateway carries no audio on the way in. It checks who may speak and signs a link good for one utterance. |
| UK customers want personal data processed in the UK (T19). | A voice is personal data. The speech service must process audio in London and keep nothing. |
| The chat runs in a cross-origin iframe under a strict content policy (`default-src 'none'`). | The host page must grant the microphone to our frame. The policy names the speech service's socket, and nothing else new (section 8). |
| The first load is held under 100 KB compressed. | All voice code loads on the first press of a voice button, as one chunk of 60 KB or less. |

## 3. Where the time goes

From the moment the visitor stops speaking to the first sound of the answer:

| Step | Push to talk | Hands-free | Who |
|---|---|---|---|
| Knowing they have finished | 0 (they let go) | 0.6 to 0.8 s of silence | us |
| The last words recognised | about 0.2 to 0.5 s (estimate) | included above | speech service |
| The gateway asks PF | at most 150 ms (M4's budget) | same | us |
| PF's first word | 2 to 5 s | same | PF |
| The first sentence becomes sound | about 0.2 to 0.4 s (estimate) | same | speech service |
| **Total** | **about 2.5 to 6 s** | **about 3 to 6.5 s** | |

Voice products aim for about 0.5 s and accept up to 1.5 s (Voice AI primer, June 2026). PF alone takes longer than that. So:

- **Our share stays under about 1 second.** This is measured and logged per answer, like the gateway's share of the first word today.
- **The wait is audible.** A soft sound plays from the moment the question is sent until the first word arrives, so silence never reads as failure.
- **The first piece read is short.** The first sentence, or the first clause of 60 characters or more, is read alone. After that, sentences are joined into pieces of up to about 250 characters.
- **Nothing is set up after the visitor speaks.** The microphone, the audio output and the socket to the speech service are prepared on the button press, which also satisfies iPhone's rule that audio starts from a tap.
- **Later, if measured worthwhile:** create the PF conversation when listening starts, since a new chat's first question pays for creating it.

## 4. The provider path (M11-T1)

Speech-to-text and text-to-speech are separate, each behind a small interface with a fake for tests (D4):

- `Listener`: a language in, an address out, where the visitor's browser sends audio frames and reads partial and final text.
- `Speaker`: text in, audio out.

Two kinds of engine sit behind them.

### 4.1 Chrome's own recognition, the "Chromium" path

Browsers have a built-in recogniser, `SpeechRecognition`:

- **Where the audio goes.**
  - By default, Chrome streams the audio to Google, with no published retention terms and no choice of region.
  - Since Chrome 139 (August 2025), it can recognise **on the device** (`processLocally`), so the audio never leaves the computer.
  - On-device recognition works only on desktop Chrome (Windows, macOS, Linux), not on Android or ChromeOS.
  - Each language needs a download of about 60 MB. Whether en-GB is offered is not confirmed.
- **Edge:** on-device recognition only in preview builds, and not in en-GB.
- **Safari:** sends audio to Apple, with the `webkit` prefix. Continuous listening is unreliable on iPhone.
- **Firefox:** has no recogniser today. Mozilla plans an on-device-only one for desktop in Firefox 161.
- **Inside our frame,** the host page must grant `microphone`, and `on-device-speech-recognition` for the on-device mode.

So the browser's recogniser cannot be the main path: it is missing on Firefox and in app web views, and in its default mode it sends UK visitors' voices to Google or Apple on unknown terms. It is still worth having where it is safe:

- **On the device** (default `on_device`): used when Chrome says the language is installed. There is no network, no cost and no residency question. Otherwise the cloud path is used.
- **Anywhere** (`allowed`): an administrator may also allow the browser maker's own cloud. This suits a demo with no speech service set up. The console says plainly where the audio goes.
- **Never** (`never`).

Spoken replies through the browser's own voices (`speechSynthesis`) are the fallback when no speech service is set up. They are free and instant, but their quality depends on the device. Chrome cuts off speech after about 15 seconds, so they are fed one sentence at a time, as the cloud path is.

### 4.2 A cloud speech service, with our gateway's leave

This works in every supported browser:

- **Listening.**
  - The microphone comes first. The chat records 16 kHz 16-bit mono audio with an AudioWorklet, in 100 ms frames (3,200 bytes). A visitor may take their time over the browser's prompt, and the speech service gives up on a socket that stays silent (after about 15 seconds on Transcribe, a figure not confirmed here), so nothing is asked of the gateway or the service until the microphone is open. A refused or missing microphone asks for no link.
  - Then the chat asks the gateway for a link (`POST /v1/voice/listen`). The gateway checks who may speak, then signs the address of the speech service's own WebSocket, good for one utterance.
  - The chat opens that socket and sends its frames there, in the service's own framing. Frames recorded while the socket was opening are kept, the last 20 seconds of them, and sent first, in order, so the visitor's first words are not lost.
  - Partial and final text come back on the same socket. The gateway hears none of it.
  - The end-of-speech rule runs from the first frame recorded, and recording stops as soon as the visitor has finished. After a quiet spell the link alone can take about 15 seconds (the database is waking), so a short question is often finished before the socket opens. It is not lost: when the socket opens, the frames kept are sent, then the frame that ends the stream, and the question is what the service hears in them.
  - Nothing is sent that is not worth hearing. If nothing loud enough to be speech was recorded (8 seconds of silence, or Done pressed at once), or the visitor cancels (Escape, the cross, a page hidden during a conversation), listening ends with nothing heard: no socket is opened if the link is still on its way, and one that is opening is closed.
- **Speaking.**
  - A question sent with `speak: true` makes the gateway read the answer aloud as it streams. Its speakable text is cut into pieces, each piece is synthesised (two ahead at most), and the audio comes back in the answer's own stream as `speech.audio` events, in order. The chat plays them through Web Audio.
  - Because the gateway reads only its own agent's answers, it can never become a free text-to-speech service for anyone who calls it.
  - A failure to speak is logged and leaves the text answer untouched.

### 4.3 Which cloud

| | Azure AI Speech, UK South | AWS Transcribe and Polly, London | Google Cloud | Deepgram |
|---|---|---|---|---|
| Processed in London | Yes, both | Yes, both | Text-to-speech yes; speech-to-text (Chirp 3) only in the EU or US multi-regions | EU endpoint, no UK |
| Audio and text kept by default | No: real-time audio stays in server memory; prebuilt voices keep neither text nor audio | **Yes: kept and used to improve the service** unless the AWS Organization sets an AI opt-out policy | Speech-to-text not logged unless opted in; text-to-speech not checked | Opt out on every request |
| Default limits | 100 concurrent recognitions; 30 syntheses a second (up to 1,000 on request) | 25 concurrent streams; Polly neural 8 a second | 300 concurrent streams | 150 concurrent streams |
| Price | about $1 an hour to recognise; about $16 a million characters to speak (third-party figures) | $0.01 a minute to recognise (US price, 2026); $16 a million characters neural | $0.016 a minute; Chirp 3 HD voices $30 a million | $0.0048 a minute |
| What it needs from us | A Speech resource in UK South and its key in Secrets Manager | An AWS administrator to add `transcribe:` and `polly:` to the `ucp-dev-boundary` permissions boundary and the task role, plus the Organization's AI opt-out policy | A GCP project, gRPC libraries | A new supplier |
| Calling it from Python | Speech SDK (native, adds two system libraries to the image); text-to-speech is a plain HTTPS call | Our own SigV4 signing and AWS event-stream framing (about 100 lines; no AWS library, as decided on 14 November); Polly is one signed HTTPS call per piece | `google-cloud-speech` (gRPC) | WebSocket, no library |
| Latency | not published | not published | not published | about 0.06 s after speech ends (independent benchmark) |

**Recommendation: Azure AI Speech in UK South**, for both directions:

- It is the only option that keeps audio in London and stores nothing, without a policy change at organisation level.
- Its limits are four times AWS's.
- It needs no change from an AWS administrator. Its key goes into Secrets Manager under `ucp-dev/`, which the boundary already allows.
- Azure is also the next cloud in our plan (section 11 of the breakdown).

The cost is a second supplier beside AWS. AWS is the alternative if one supplier matters more: the adapter is the same size, but it waits for the two administrator changes. Whichever is chosen, the provider's region is set to match each deployment's region (dev: the provider's nearest region to us-east-1; production: London).

**Chosen for dev: AWS** (your decision, 19 November).
- Dev holds test data only, in the US, so AWS keeping audio by default does not touch UK visitors.
- Before production in London, either the AWS Organization's AI opt-out policy is set, or Azure is used.
- The adapter is `backend/ucp/aws_speech.py` (section 10).

## 5. How it runs

```mermaid
sequenceDiagram
    participant V as Visitor
    participant C as Chat (iframe)
    participant G as Gateway
    participant S as Speech service
    participant P as PF agent
    V->>C: presses the voice button
    C-->>V: the browser's microphone prompt, where it asks
    V->>C: allows the microphone: recording starts
    C->>G: asks for a link, with its session token
    G-->>C: the speech service's socket address, signed for one utterance
    C->>S: opens the socket, and sends what was recorded meanwhile
    loop while speaking
        C->>S: 100 ms audio frame
        S-->>C: partial text, shown in the box
    end
    C->>S: an empty frame: the visitor has stopped (at once on opening, if they already had)
    S-->>C: final text, then the socket closes
    C->>G: sends the question with speak on
    G->>P: the question
    C-->>V: soft waiting sound
    P-->>G: answer text, streaming
    G-->>C: answer text, drawn as it arrives
    G->>S: first speakable sentence
    S-->>G: audio
    G-->>C: speech audio event
    C-->>V: reads the answer aloud
```

The text path is unchanged: the question goes through today's endpoint and its answer streams as today. Voice adds the link and the speech service's socket in front, and the audio events alongside.

### 5.1 What other modules depend on

- **Public settings (`WidgetConfig`):**
  - `voice_enabled` (off by default, R11);
  - `voice_language` (BCP 47, default `en-GB`);
  - `browser_speech`: `never`, `on_device` (default) or `allowed`.

  The console's Look station gets the three, beside the attachments switch. Which cloud is used is a server setting, never sent to the browser.
- **Asking with voice:** `SendMessage.speak: bool`, default false.
- **The answer's stream:** a new event `speech.audio`, carrying `{index, text, audio}`. `audio` is base64 MP3 at 24 kHz and 48 kbit/s, which every supported browser decodes, about 8 KB a second of speech after base64. Chats that do not know the event ignore it.
- **The link, `POST /v1/voice/listen`:**
  - The body is `{"language"}`, and the session token goes in the `Authorization` header, as on every call. The request must come from our own origin.
  - The reply is `{"url", "expires_in"}`: a WebSocket address at the speech service, to be opened within 60 seconds. It fixes the language, the encoding and the sample rate.
  - A refusal is the usual `ApiError`, so the problem kinds in the chat stay as they are: `rate_limited` reads as busy, `session_expired` as ended, anything else as unavailable.
- **The speech service's socket** (Amazon Transcribe's streaming protocol, in AWS's event-stream frames; `web/widget/src/voice/eventstream.ts`):
  - The chat sends each audio frame as an `AudioEvent`. An `AudioEvent` with no audio ends the stream.
  - The service answers with `TranscriptEvent` messages. Each result is partial or finished; what was heard so far is the finished results, then the partial one, cut to 4,000 characters.
  - The service then closes the socket, and the last text heard is the question.
  - An `exception` message is a refusal: `LimitExceededException` reads as busy, anything else as unavailable. So does a frame whose lengths or checksums do not hold.
- **The loader:** `iframe.allow` gains `microphone` and `on-device-speech-recognition`, only when the widget has voice switched on.
- **Consent:** a `voice_consents` table (migration 0012) records the visitor, the widget, the time and the version of the notice they accepted.

### 5.2 Speakable text

Answers are Markdown with tables, code, charts and diagrams. They are read aloud from a speakable version:

- Headings, paragraphs and list items are read as sentences.
- Emphasis marks are dropped, and links are read by their words.
- A table, a code block, a chart, a diagram or a formula is not read out. It is replaced by one short sentence, such as "There is a table in the chat."

## 6. Scaling

**Load on the gateway:**

| | Per visitor | 100 visitors at once |
|---|---|---|
| Listening | one short request for a link per utterance; no audio | 100 short requests; no audio |
| Speaking (down only) | about 8 KB/s, one event per piece | about 0.8 MB/s |

- The audio, 32 KB/s in 10 frames a second, goes from the browser to the speech service and never through the gateway.
- Frames are 100 ms, not 20 ms, so the browser frames and sends five times fewer messages. This adds at most 0.1 s.
- Visitors hold the socket only while the microphone is open.

**How many visitors listen at once.** At 1,000 spoken questions an hour, each about 8 seconds long, about 2 visitors are listening at any moment. At 20,000 an hour, about 44 are. The speech service's limits (100 concurrent recognitions on Azure, 25 on AWS) bind long before the gateway does. Raise them before a large customer goes live.

**Limits we enforce, as for text (M12-T4),** all when the link is asked for, since no audio passes through us:
- the token, one of the widget's own languages, and the visitor's consent, all checked before a link is given;
- 10 utterances a minute per visitor (`Limits.utterances_per_minute_per_session`);
- 20 listeners at once per tenant (`Limits.concurrent_listeners`). With no socket of ours to count, a tenant's listeners are its links of the last ten seconds, counted in PostgreSQL so that every instance counts together;
- a link is good for 60 seconds, and fixes the language, the encoding and the sample rate;
- at most 60 seconds per utterance. The chat stops there. The gateway can no longer end a stream that runs too long: a client that ignores the limit is bounded by the limits above and by the speech service's own quota of streams.

A daily allowance of minutes per widget is left for later, with the text quotas it would sit beside (D11).

When the speech service is full or down, the chat says so and the visitor can type. The circuit breaker used for PF is reused per speech service.

**Releases:**
- A release cuts no one off mid-sentence: the socket is the speech service's, not ours.
- A socket that drops ends listening, and the visitor keeps what was heard so far.

**Growing:**
- **Listening** needs no capacity of ours: an utterance costs the gateway one short request. The speech service's quota of streams is the limit to raise.
- **Speaking** runs inside the answer's own request, and grows as answers do.
- **WebSocket, not WebRTC.** WebRTC is the usual choice for full-duplex voice with interruption over poor mobile networks. It needs relay (TURN) servers and UDP, which nothing of ours carries. Utterances here are short and one way at a time, so a WebSocket is enough. WebRTC is reconsidered only if interrupting by voice (barge-in) becomes a requirement.

**Cost, at Azure's third-party prices:**
- **A college-sized load,** 500 spoken questions a day: 8 seconds each is about 67 minutes a day, about $1.10 to recognise. Answers read at 500 characters each are 250,000 characters a day, about $4. That is roughly $150 a month.
- **The browser's own engines** cost nothing.

## 7. Security, privacy and consent

- **No audio is kept.**
  - The gateway never receives the visitor's audio: it goes from the browser to the speech service. No audio is written anywhere: no table, file or log.
  - Recognised text becomes the question, which is stored as any typed question is.
  - The recommended service keeps nothing.
  - M11-T4's "unless configured" is left for later: there is no setting to keep audio.
- **Consent before the first recording.**
  - A short notice appears the first time a visitor presses a voice button. It says what happens to their voice, and which company processes it when that is the browser maker.
  - Continue records the consent; Cancel leaves the chat as it was.
  - The browser's own microphone prompt follows. A refusal there is explained in the chat, with how to allow it.
- **Listening stops when the page is hidden.** Visitors are never recorded from a background tab.
- **New threat-model entry, T23: a visitor's voice is kept, sent abroad, or the voice route is abused.** Its mitigations are the points above plus:
  - the same-origin check on the request for a link, which carries the session token in its header, never in an address;
  - a link signed for one utterance: good for 60 seconds, its language and audio format fixed, made with a temporary key that can do nothing else;
  - the limits in section 6;
  - text-to-speech only for the agent's own answers;
  - the provider's region pinned to the deployment's.

## 8. In the browser

- **The host page.** Our loader asks for the microphone on the frame. A host whose own `Permissions-Policy` header restricts the microphone must add our origin to it, for example `Permissions-Policy: microphone=(self "https://chat.example")`. M11-T5 documents this in the integration guide, beside the content-policy line.
- **Prompts.** In Chrome, the microphone prompt names the host site, since our frame borrows the host's permission. Safari asks on each visit.
- **Our content policy gains one address:**
  - the speech service's socket, which the gateway writes into `connect-src` from its own settings (`wss://transcribestreaming.REGION.amazonaws.com:8443` on AWS);
  - the AudioWorklet is a script file of our own (`script-src 'self'`);
  - the audio is decoded into Web Audio, never loaded from an address.
- **The visitor's network** must let the browser out on port 8443, where Transcribe's socket answers. Where it does not, the chat says voice is unavailable and, where the widget allows, listens with the browser's own recogniser.
- **iPhone.** The audio output is unlocked on the button press. Recognition through Safari's own engine is push-to-talk only, as its continuous mode is unreliable.
- **No microphone, or a refusal.** The buttons say why when pressed, and typing is unaffected.

## 9. Tasks and order

Feature branches into `module/m11-voice`. Everything up to task 4 is built and tested here against a fake speech service, so no AWS resource is woken.

| # | Branch | What | Tests |
|---|---|---|---|
| 1 (#141) | `feature/m11-voice-contract` | The settings, `speak`, the `speech.audio` event and the socket messages in the message format; the console switches; the loader's `allow` | Protocol examples; console unit test; loader unit test that `allow` follows the switch |
| 2 (#142) | `feature/m11-voice-gateway` | `ucp/speech.py` with the two interfaces and a fake; the voice socket with its limits, quota and consent table; speaking answers in `Turns`; speakable text | Unit: speakable text, piece-cutting. Backend: size, length, rate and format limits, origin and token, quota, consent. Integration: a turn with `speak` streams text and audio in order; a speech failure leaves the text whole; no audio written anywhere |
| 3 (#143) | `feature/m11-voice-chat` | The two buttons, consent notice, listening and speaking states, play, pause and stop; the AudioWorklet and Web Audio queue; the browser's own engines with the on-device check | Unit: recording and playback states. UI: permission granted, denied and withdrawn; no microphone; page hidden; keyboard only; phone width. End to end on Chromium with a recorded question as the fake microphone (`--use-file-for-fake-audio-capture`): speak, confirm, send, hear the reply. Accessibility scan |
| 4 (#144) | `feature/m11-voice-aws` | The chosen service's adapter; Terraform for its secret and region (applied only when you next wake dev) | Integration against the real service: an en-GB recording transcribes, and synthesised audio decodes. Gated like the PF staging test |
| 5 (#144) | with task 4 | This document kept current; the host permission guide (T5); threat model T23; the browser matrix; `DESIGN.md`; the breakdown | |

**Left for later:**
- interrupting the reading by voice (a tap stops it now);
- WebRTC;
- keeping audio on request (T4's "unless configured");
- choosing the voice per widget (a British neural voice is used for now);
- languages beyond English in the chat's own words. The voice language is already a setting.
- reading text into the speech service as it streams, rather than piece by piece (Azure's text-streaming mode, Polly's bidirectional mode);
- real-device passes on iPhone and Android, with the rest of real-device testing before production.

## 10. As built

| Part | Where | What it does |
|---|---|---|
| Settings | `WidgetConfig.voice_enabled`, `voice_languages`, `browser_speech` (`backend/ucp/protocol.py`) | Off by default. The list of languages is `VOICE_LANGUAGES`; the first chosen is the default. |
| Console | Look station (`web/console/src/look.tsx`) | The voice switch. The languages, as a field that opens onto each language, and each language onto its regions with a checkbox (at least one always stays). The default language, and the browser's own recogniser. Install shows the host's microphone line when voice is on. |
| Loader | `web/loader/src/index.ts` | `allow="microphone; on-device-speech-recognition"` on the frame, only when voice is on. |
| Gateway | `backend/ucp/speech.py`, `backend/ucp/gateway/voice.py`, `backend/ucp/turns.py` | The two interfaces; the link for one utterance and its checks (`POST /v1/voice/listen`); consent (`voice_consents`, migration 0012); answers read aloud as `speech.audio` events. `UCP_SPEECH` picks `none` (the browser's engines), `fake` (tests) or `aws`. |
| AWS | `backend/ucp/aws_speech.py`, `infra/aws/stack/service.tf` | The presigned address of Transcribe's streaming WebSocket, which the visitor's browser opens. Polly's neural voices, one signed request per piece. Signature Version 4 and the role's credentials (`backend/ucp/aws.py`), with no AWS library. |
| Chat | `web/widget/src/voice/` | The voice bar, loaded on the first press (5 KB) with its AudioWorklet (1.4 KB). Dictation, the conversation and the player. The speech service's socket and AWS's event-stream frames (`listen.ts`, `eventstream.ts`). |
| Stand-in | `backend/faketranscribe.py` | The speech service's socket for development and the browser journeys: the same frames, and a fixed question heard in any voiced audio. |

### Languages

There are 21 languages, those that both Transcribe streaming and Polly's neural voices serve:
- English (United Kingdom, United States, Australia, India, Ireland, New Zealand, South Africa);
- Arabic (United Arab Emirates);
- Chinese (China);
- Dutch;
- French (France, Canada);
- German;
- Hindi;
- Italian;
- Japanese;
- Korean;
- Portuguese (Brazil, Portugal);
- Spanish (Spain, United States).

How they are chosen:
- **An administrator** opens Languages on the Look station, opens a language, ticks its regions, then picks the default.
- **A visitor** starts in the language they chose last time, else the first of their browser's languages the widget offers, else the default. They can change it in the voice bar.
- **The chat's own words** stay in English. Translating them is separate work (M2-T11).
- **The voices** are Polly's neural ones, one per language (`aws_speech.LANGUAGES`). Each was chosen from Polly's published list and is still to be confirmed by the live check below.

### Running it

| Where | Listening | Speaking |
|---|---|---|
| This machine, as set up (`devstack.py`, `UCP_SPEECH` unset) | Chrome's own recogniser, on the device where the language is installed, or on Google's servers where the widget allows it (the dev and local widgets do) | The browser's own voices |
| This machine with `UCP_SPEECH=aws` | Transcribe in `us-east-1`, through a link signed with this machine's AWS credentials | Polly |
| Dev on AWS (`UCP_SPEECH=aws`, set by Terraform) | Transcribe, through a link signed with the gateway's role | Polly |
| The browser journeys (`e2e/gateway.config.ts`) | The stand-in for the speech service's socket, from Chromium's fake microphone | Silence, played through Web Audio |

**What AWS has to allow.**
- **Permission:** the permissions boundary and the deployer's policy each carry one statement, `SpeechInTheDeploymentsRegion`. It allows `polly:SynthesizeSpeech` and `transcribe:StartStreamTranscriptionWebSocket`, in `us-east-1` only. An administrator published both on 24 November (`infra/aws/iam/README.md`, "Updating a policy").
- **The way out:** Polly answers the gateway on port 443, as PF does. Transcribe's streaming socket answers on port 8443 only, and it is now the visitor's browser that opens it, so the chat page's content policy names that port (section 8) and the gateway needs no way out to it.
- Where AWS refuses or cannot be reached, the chat says voice is unavailable and, where the widget allows, listens and speaks with the browser's own engines instead.

**Checked against AWS:**
- **19 November, without the permission:** Polly and Transcribe both accepted our signature and refused only for lack of permission. Transcribe's refusal came back as an event-stream frame, which our code read.
- **24 November, with it, speaking:** on the hosted sample page, a voice conversation through the dev gateway had every piece of its answer voiced by Polly (ten of ten, as MP3).
- **24 November, with it, listening:** from the build machine, the gateway's own Transcribe code heard an en-GB recording word for word. From the dev gateway the connection timed out: its security group let it out on port 443 only. A rule was added for that; listening through dev is to be checked once the rule is applied.
- **27 November, the Lambda build:** the chat's own framing holds the same bytes in its tests as the gateway's (`web/widget/tests/voice/eventstream.test.ts`, `backend/tests/test_aws_speech.py`), and the browser journeys speak to the stand-in. A browser has not yet spoken to Transcribe itself: to be checked on dev. The socket is opened only once the microphone is recording, so the time a visitor takes over the microphone prompt no longer counts against Transcribe's wait for the first audio.

## 11. Sources

- Chrome 139 release notes (on-device speech recognition): https://developer.chrome.com/release-notes/139
- On-device recognition platforms, blink-dev, May 2026: https://groups.google.com/a/chromium.org/g/blink-dev/c/cD_-fohuHrs
- Web Speech API on MDN: https://developer.mozilla.org/docs/Web/API/Web_Speech_API/Using_the_Web_Speech_API
- Edge's recognition: https://learn.microsoft.com/en-us/microsoft-edge/web-platform/speech-recognition-api
- Browser support: https://caniuse.com/speech-recognition and https://caniuse.com/speech-synthesis
- Firefox's plan, October 2026: https://groups.google.com/a/mozilla.org/g/dev-platform/c/6f4l8P9hO6o
- Azure Speech regions: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/regions
- Azure Speech limits: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits
- Azure speech-to-text data: https://learn.microsoft.com/legal/cognitive-services/speech-service/speech-to-text/data-privacy-security
- Azure text-to-speech data: https://learn.microsoft.com/en-us/legal/cognitive-services/speech-service/text-to-speech/data-privacy-security
- Azure synthesis latency: https://learn.microsoft.com/en-us/azure/ai-services/speech-service/how-to-lower-speech-synthesis-latency
- AWS Transcribe opt-out: https://docs.aws.amazon.com/transcribe/latest/dg/opt-out.html
- AWS Transcribe streaming: https://docs.aws.amazon.com/transcribe/latest/dg/streaming-setting-up.html
- AWS Transcribe pricing: https://aws.amazon.com/transcribe/pricing/
- Polly limits: https://docs.aws.amazon.com/polly/latest/dg/limits.html
- Polly bidirectional streaming: https://docs.aws.amazon.com/polly/latest/dg/bidirectional-streaming.html
- Google Chirp 3: https://docs.cloud.google.com/speech-to-text/docs/models/chirp-3
- Google speech-to-text limits: https://docs.cloud.google.com/speech-to-text/docs/quotas
- Deepgram regions: https://developers.deepgram.com/reference/regional-endpoints
- Streaming speech-to-text benchmark, June 2026: https://www.artificialanalysis.ai/articles/new-streaming-speech-to-text-benchmark-aa-wer-streaming
- Voice AI primer, June 2026: https://voiceaiandvoiceagents.com/
