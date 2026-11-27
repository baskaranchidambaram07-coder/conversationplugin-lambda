// The Sites and install stop (M9-T5): the sites that may show the chat, what the customer's web team adds to their
// pages, filled in for this widget, and a check of one of those pages. The check also says whether the widget is
// live for that site, because a page can carry the code and still show nothing until the widget is published. The
// snippets are the College guide's own (docs/college-sandbox-guide.md); the token-signing code is the tested
// examples (examples/token-signing), shown as they are.
import { type ReactNode, useId, useState } from "react";

import dotnet from "../../../examples/token-signing/dotnet/Program.cs?raw";
import go from "../../../examples/token-signing/go/sign.go?raw";
import java from "../../../examples/token-signing/java/Sign.java?raw";
import node from "../../../examples/token-signing/node/sign.mjs?raw";
import php from "../../../examples/token-signing/php/sign.php?raw";
import python from "../../../examples/token-signing/python/sign.py?raw";
import { call } from "./api";
import type { WidgetDocument } from "./App";
import { Field, SitesEditor } from "./editors";
import { strings as t } from "./strings";
import { Glyph, ICON, Lamp, type State } from "./ui";

const LANGUAGES = { Node: node, Python: python, Java: java, ".NET": dotnet, Go: go, PHP: php };

type Check = { check: "page" | "script" | "policy" | "live"; ok: boolean; detail: string | null };

/** Code to copy. Markup and policy lines may `wrap`, so a whole tag is read without scrolling; programs never do. */
function Snippet({ label, code, wrap }: { label: string; code: string; wrap?: boolean }) {
  const [copied, setCopied] = useState(false);
  return (
    <figure className={wrap ? "snippet wrap" : "snippet"}>
      <figcaption>
        <span>{label}</span>
        <button
          type="button"
          className="quiet"
          onClick={() =>
            void navigator.clipboard?.writeText(code).then(() => {
              setCopied(true);
              setTimeout(() => setCopied(false), 2000);
            })
          }
        >
          {copied ? t.copied : t.copy}
        </button>
      </figcaption>
      <pre tabIndex={0}>
        <code>{code}</code>
      </pre>
    </figure>
  );
}

const queue = `window.UCP =
  window.UCP ||
  function () {
    (UCP.q = UCP.q || []).push(arguments);
  };
`;

function pageScript(widgetId: string, method: "portal" | "provider" | null, target: boolean): string {
  const token =
    method === "portal"
      ? `
  getToken: () =>
    fetch("/widget-token", { credentials: "same-origin" }).then((reply) =>
      reply.ok ? reply.text() : Promise.reject(new Error(\`no token: \${reply.status}\`)),
    ),`
      : method === "provider"
        ? `
  getToken: () => yourSignIn.idToken(), // the visitor's ID token from your sign-in library`
        : "";
  return `${queue}
UCP("mount", {
  widgetId: "${widgetId}",${target ? `\n  target: "#assistant",` : ""}${token}
});
`;
}

/** What the checks add up to: whether a visitor to that page gets the assistant, and if not, the one reason. A page
 *  with everything in place still shows nothing while the widget is not live, or is live without that site. */
export function verdict(checks: Check[], published: boolean): "shows" | "notLive" | "waiting" | "fix" {
  if (checks.some((one) => !one.ok && one.check !== "live")) return "fix";
  if (checks.every((one) => one.ok)) return "shows";
  return published ? "waiting" : "notLive";
}

export function Install(props: {
  widgetId: string;
  gateway: string | null;
  document: WidgetDocument;
  state: State;
  readOnly: boolean;
  saving: boolean;
  saved: boolean;
  trouble: ReactNode; // why the sites could not be saved
  onSites: (sites: string[]) => Promise<boolean>;
  onContinue: () => void;
}) {
  const { widgetId, gateway, document, state, readOnly, saving, saved, trouble, onSites, onContinue } = props;
  const [page, setPage] = useState("");
  const [picked, setPicked] = useState<string | null>(null); // a site, or "" for another page; null until chosen
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [checking, setChecking] = useState(false);
  const [language, setLanguage] = useState<keyof typeof LANGUAGES>("Node");
  const tabs = useId();
  const sites = document.allowed_domains;
  // The check offers each named site's front page, so its address is not typed twice. A starred site names no one
  // page, and the code may be on an inner page only: those are typed, as "another page".
  const named = sites.filter((site) => !site.includes("*"));
  const choice = picked !== null && (picked === "" || named.includes(picked)) ? picked : (named[0] ?? "");
  const address = choice ? `${choice}/` : page.trim();

  const loader = `<script async src="${gateway}/loader.js"></script>`;
  const signedIn = document.sign_in !== "anonymous" && document.identity;
  const method = signedIn ? (document.identity?.secret ? "portal" : "provider") : null;
  const tag = method ? `<script src="assistant-setup.js"></script>\n${loader}` : `<script async src="${gateway}/loader.js" data-widget-id="${widgetId}"></script>`;

  async function check() {
    setChecking(true);
    try {
      setChecks((await call<{ checks: Check[] }>("POST", `/widgets/${widgetId}/install-check`, { page: address })).checks);
    } catch {
      setChecks([{ check: "page", ok: false, detail: t.checkFailed }]);
    } finally {
      setChecking(false);
    }
  }

  const found = checks && verdict(checks, state !== "setup");
  const checkButton = (
    <button type="button" className="secondary" disabled={!address || checking} onClick={() => void check()}>
      {checking ? t.checking : t.check}
    </button>
  );

  return (
    <div className="editor install">
      <section>
        <h3>{t.sitesTitle}</h3>
        <p className="hint">{t.sitesIntro}</p>
        <SitesEditor value={sites} onChange={onSites} readOnly={readOnly} busy={saving} />
        <output aria-live="polite" className="note">
          {saved ? t.saved : ""}
        </output>
        {trouble}
      </section>
      {gateway ? (
        <>
          <section>
            <h3>{t.everyPage}</h3>
            <p className="hint">{method ? t.everyPageSignedIn : t.everyPageHint}</p>
            <Snippet label={t.htmlLabel} code={tag} wrap />
            {method && <Snippet label="assistant-setup.js" code={pageScript(widgetId, method, false)} />}
            {/* The code alone never makes the assistant appear: said where the code is copied. */}
            {state !== "live" && (
              <p className="callout">
                <Lamp state={state} />
                <span>{state === "setup" ? t.codeAlone : t.codeWaiting}</span>
              </p>
            )}
          </section>
          {method === "portal" && (
            <section>
              <h3>{t.endpoint}</h3>
              <p className="hint">{t.endpointHint}</p>
              <Snippet
                label={t.endpointSettings}
                code={`UCP_ISSUER=${document.identity?.issuer ?? ""}\nUCP_WIDGET_ID=${widgetId}\nUCP_SECRET_ID=<the ID before the colon in the shared secret>\nUCP_WIDGET_SECRET=<the rest of the shared secret>`}
              />
              <div className="tabs" role="tablist" aria-label={t.languages}>
                {Object.keys(LANGUAGES).map((name) => (
                  <button
                    key={name}
                    type="button"
                    role="tab"
                    id={`${tabs}-${name}`}
                    aria-selected={language === name}
                    aria-controls={`${tabs}-panel`}
                    className="quiet"
                    onClick={() => setLanguage(name as keyof typeof LANGUAGES)}
                  >
                    {name}
                  </button>
                ))}
              </div>
              <div role="tabpanel" id={`${tabs}-panel`} aria-labelledby={`${tabs}-${language}`}>
                <Snippet label={t.endpointCode(language)} code={LANGUAGES[language]} />
              </div>
            </section>
          )}
          {/* What only some sites need waits folded, so the stop reads: name the sites, add the code, check a page. */}
          <div className="folds">
            <details>
              <summary>{t.inPage}</summary>
              <p className="hint">{t.inPageHint}</p>
              <Snippet label={t.htmlLabel} code={`<main id="assistant"></main>\n<script src="assistant-setup.js"></script>\n${loader}`} wrap />
              <Snippet label="assistant-setup.js" code={pageScript(widgetId, method, true)} />
            </details>
            <details>
              <summary>{t.policyTitle}</summary>
              <p className="hint">{t.policyHint}</p>
              <Snippet label={t.policyLabel} code={`script-src ${gateway}\nframe-src ${gateway}\nconnect-src ${gateway}\nimg-src ${gateway}`} wrap />
            </details>
            {document.public.voice_enabled && (
              // Voice (M11-T5): the loader asks for the microphone on the chat's frame, which a host's own policy can forbid.
              <details>
                <summary>{t.microphoneTitle}</summary>
                <p className="hint">{t.microphoneHint}</p>
                <Snippet label={t.microphoneLabel} code={`Permissions-Policy: microphone=(self "${gateway}")`} wrap />
              </details>
            )}
          </div>
          <section>
            <h3>{t.checkTitle}</h3>
            <p className="hint">{t.checkHint}</p>
            {named.length > 0 && (
              <fieldset>
                <legend>{t.pageToCheck}</legend>
                <ul className="choices">
                  {[...named, ""].map((site) => (
                    <li key={site} className={choice === site ? "chosen" : undefined}>
                      <label>
                        <input
                          type="radio"
                          name={`${tabs}-page`}
                          checked={choice === site}
                          onChange={() => {
                            setPicked(site);
                            setChecks(null); // what was found belongs to the page checked before
                          }}
                        />
                        {site ? <code>{site}/</code> : <span>{t.anotherPage}</span>}
                      </label>
                    </li>
                  ))}
                </ul>
              </fieldset>
            )}
            {choice ? (
              <div className="inline">{checkButton}</div>
            ) : (
              <Field label={t.pageAddress} hint={named.length > 0 ? t.pageAddressHint : undefined}>
                {(id) => (
                  <div className="inline">
                    <input
                      id={id}
                      type="url"
                      inputMode="url"
                      spellCheck={false}
                      placeholder={sites[0] ? `${sites[0].replace("*.", "www.")}/` : "https://"}
                      value={page}
                      onChange={(event) => setPage(event.target.value)}
                      onKeyDown={(event) => event.key === "Enter" && address && !checking && void check()}
                    />
                    {checkButton}
                  </div>
                )}
              </Field>
            )}
            <div className="checked" aria-live="polite">
              {checks && found && (
                <>
                  <p className={`verdict ${found}`}>
                    <Glyph path={found === "shows" ? ICON.check : ICON.cross} />
                    <span>{t.verdict[found]}</span>
                    {(found === "notLive" || found === "waiting") && (
                      <button type="button" className="secondary" onClick={onContinue}>
                        {found === "waiting" ? t.reviewAndPublish : t.station.live}
                        <Glyph path={ICON.on} />
                      </button>
                    )}
                  </p>
                  <ul className="checks">
                    {checks.map((one) => (
                      <li key={one.check} className={one.ok ? "pass" : "fail"}>
                        <Glyph path={one.ok ? ICON.check : ICON.cross} />
                        <span>
                          {t.checkName[one.check]} <b>{one.ok ? t.passed : t.failed}</b>
                          {one.detail && (one.check !== "page" || !one.ok) ? `: ${one.detail}` : ""}
                        </span>
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          </section>
        </>
      ) : (
        <p className="problem">{t.noGateway}</p>
      )}
      <div className="actions">
        <button type="button" className="primary" onClick={onContinue}>
          {t.continueTo(t.station.live)}
        </button>
      </div>
    </div>
  );
}
