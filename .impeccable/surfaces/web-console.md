---
version: 1
slug: "web-console"
primary_target: "web/console"
related_targets: []
---

# Admin console (web/console)

Mode: Operate. Audience: customer administrators (and our platform administrators) setting up a widget without an engineer, mostly once per widget, then returning to change the look or roll back. Job: get a widget from nothing to live on their site, inside the 60-minute promise, and keep it right afterwards. Constraints: WCAG 2.2 AA with full keyboard use; 320px to wide desktop; nothing secret shown after saving; the console cannot be framed; the chat's own component draws the preview; fonts self-hosted (font-src 'self'), no inline styles. The PF design language is a guide here, not a rule (the owner's word, 27 November 2026): its slate, cobalt, Roboto and corners stay; its cards-on-canvas arrangement does not.

Why it was redesigned: the owner found the interim re-skin plain and dated, asked for a fluid design, and had twice put a script tag on a site and seen no assistant, because nothing said the widget was not live.

## Direction contract

THESIS: The console is the product's concourse: one board line says, in the same place on every page, whether visitors can see the assistant, and one calling-points line runs from the agent down to Go live. It refuses the boxed admin: cards on a grey canvas, a row-of-circles stepper, hero-number tiles, a last tab that hides publishing.

OWN-WORLD: A deep cobalt-navy board (#0b1a3b, #0e1830 in the dark) carries the top bar and the status line in both themes; the page under it is white (#070c1e in the dark) with no cards. Three lamps: a lit green disc for live, an amber half disc for changes waiting, a hollow ring for not live. Roboto throughout; the board voice is Roboto at 84% width, 600, capitals, for state words only; titles at 88% width, 700; headings at 92%. The journey line is ink, 2px, solid behind and dashed ahead. Cobalt only on what can be pressed or is chosen. Controls 8px.

STORY: The administrator always knows whether visitors can see the assistant, does the one next thing down the line, and ends by publishing.

FIRST VIEWPORT: The navy top bar: product, organisation, theme, account. Under it the board line, full width: lamp, state word, one sentence, one action. On the page: a way back, the widget's title and its two views, then the calling-points line down the left with five stops (Agent, Who may chat, Look, Sites and install, Go live), each closed stop one row that sums up what it holds; the open stop's settings under its name at a held measure of 680px, the chat's preview floating at the far right over the round button that opens it. The line ends in the lamp. Signature interaction: a state that changes turns its cell over once, as a board's flap does; an opened stop's settings rise 8px into place.

FORM: The departures board and its calling-points line, candidate 5 of 7 on the grounded list (assigned by the roll). The brief pins the PF family, so the board's black and amber are translated into PF's navy slate and state colours. seed:c9a80a050b7d531f

Raised by the hand it beat:
- Fixed cell (split-flap board): state sits in one cell on every page and row; a change swaps the word and the lamp, never the layout.
- Next decision only (terminal wayfinding): each page signs one next action, with its minutes.
- Action-only cobalt (warm consumer app): cobalt appears only on what can be pressed.
- Held measure (centre-rail setting): forms hold their measure; extra width goes to the preview and the margin.
- Held change (boarding pass and gate board): "changes waiting" stays lit until published; it is never a passing message.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Finish

Reviewed on 27 November 2026 by the finish reviewer from captures at 1440, 1280, 900 and 390px in both themes: "fix" with eight material fixes, all made; two verdict passes; "ship" on the scored fixes. Recorded in DESIGN.md and its sidecar the same day. Never evidenced in a still, so still to be looked at in a browser: the flap and the rise, the board line's action bringing an open stop back into view, and focus, error and loading states.

## Unresolved

- On a phone the chat's preview sits under the whole Look form, far from the fields it reflects, as it did before the redesign.
- The board line does not stay at the top on a phone or a short window; there the state is said at the top of each page and at the end of the line.

- Rebuild the console on `@purple-fabric/ui` once the package can be installed, if the owner then wants the design language's own components back.
