// The admin console (M9): sign in with the company identity provider, choose the organisation, and take each
// widget down its line of five stops to go-live (the direction contract in .impeccable/surfaces/web-console.md).
// Under the top bar, the board line says on every page what stands: an organisation's widgets by state, or
// whether visitors can see the widget that is open.
import { type ReactNode, useCallback, useEffect, useId, useRef, useState } from "react";

import { ApiProblem, call } from "./api";
import { AgentEditor, Faults, SignInEditor } from "./editors";
import { changes, GoLive } from "./golive";
import { Install } from "./install";
import { type Look, LookEditor, Preview } from "./look";
import { FeedbackView } from "./feedback";
import { Deletion, NewOrganisation } from "./organisations";
import { begin, finish, type Provider, signOut, token } from "./signIn";
import { strings as t } from "./strings";
import { applyTheme, storedTheme, type Theme } from "./theme";
import { Calling, Home, type Row, stateOf } from "./home";
import { Band, Glyph, go, ICON, Lamp, onRoute, Standing, type State, useMedia } from "./ui";
import { inPlace, type Station, type StationId, stations, timeLeft } from "./track";

type Me = { subject: string; role: "platform" | "tenant" | "viewer"; tenant_id: string | null; gateway: string | null };
type Tenant = { tenant_id: string; name: string };
export type WidgetDocument = {
  tenant_id: string;
  public: { title?: string; welcome_message?: string | null; suggested_prompts?: string[]; brand_color?: string; voice_enabled?: boolean };
  allowed_domains: string[];
  sign_in: "anonymous" | "signed_in" | "both";
  agent_profile: string;
  identity?: { provider: string; issuer: string; audience?: string | null; secret?: string | null } | null;
};
type Draft = { revision: number; document: WidgetDocument };

const TENANT = "ucp-console-tenant"; // a platform administrator's last organisation, in this browser
const WIDE = "(min-width: 1180px)"; // room for the chat's preview beside the line (styles.css uses the same width)

const THEMES: Record<Theme, string> = {
  system: "M4 5h16v11H4zM8 20h8M12 16v4",
  light: "M12 3v1.5M12 19.5V21M4.6 4.6l1.1 1.1M18.3 18.3l1.1 1.1M3 12h1.5M19.5 12H21M4.6 19.4l1.1-1.1M18.3 5.7l1.1-1.1M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z",
  dark: "M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z",
};

/** Who is signed in, behind a round button at the end of the top bar: their name and role, and Sign out. */
function Profile({ me, onSignOut }: { me: Me; onSignOut: () => void }) {
  const [open, setOpen] = useState(false);
  const panel = useId();
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const away = (event: Event) => box.current?.contains(event.target as Node) || setOpen(false);
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      button.current?.focus();
    };
    addEventListener("pointerdown", away);
    addEventListener("focusin", away);
    addEventListener("keydown", escape);
    return () => {
      removeEventListener("pointerdown", away);
      removeEventListener("focusin", away);
      removeEventListener("keydown", escape);
    };
  }, [open]);

  return (
    <div className="profile" ref={box}>
      <button
        type="button"
        ref={button}
        className="avatar"
        aria-label={t.account}
        aria-expanded={open}
        aria-controls={panel}
        title={me.subject}
        onClick={() => setOpen(!open)}
      >
        <Glyph path={ICON.person} />
      </button>
      <div className="menu" id={panel} hidden={!open}>
        <p className="who">
          {me.subject} · {t.role[me.role]}
        </p>
        <button type="button" className="secondary" onClick={onSignOut}>
          <Glyph path={ICON.out} />
          {t.signOut}
        </button>
      </div>
    </div>
  );
}

/** System, Light or Dark, in the top bar. */
function ThemeSwitch() {
  const [theme, setTheme] = useState(storedTheme);
  return (
    <div className="segment theme" role="group" aria-label={t.theme}>
      {(Object.keys(THEMES) as Theme[]).map((one) => (
        <button
          key={one}
          type="button"
          className="quiet"
          aria-pressed={theme === one}
          aria-label={t.themes[one]}
          title={t.themes[one]}
          onClick={() => {
            setTheme(one);
            applyTheme(one, true);
          }}
        >
          <Glyph path={THEMES[one]} />
        </button>
      ))}
    </div>
  );
}

/** Before anyone is signed in, the whole page is the board; beside the way in, what waits inside. */
function Gate({ children, beside }: { children: ReactNode; beside?: ReactNode }) {
  return (
    <main className="gate board">
      <div className="gate-in">
        <div className="gate-say">
          <p className="mark">
            {t.product} <span>{t.console}</span>
          </p>
          {children}
        </div>
        {beside}
      </div>
    </main>
  );
}

const remembered = (key: string) => {
  try {
    return localStorage.getItem(key);
  } catch {
    return null; // storage refused: nothing is remembered, nothing breaks
  }
};

export function App() {
  const [route, setRoute] = useState(location.pathname);
  const [provider, setProvider] = useState<Provider | "failed" | null>(null);
  const [me, setMe] = useState<Me | "signed-out" | "not-administrator" | "failed" | null>(null);
  const [signInFailed, setSignInFailed] = useState(false);

  useEffect(() => {
    const follow = () => setRoute(location.pathname);
    addEventListener("popstate", follow);
    return () => removeEventListener("popstate", follow);
  }, []);

  const load = useCallback(async () => {
    if (!token()) return setMe("signed-out");
    try {
      setMe(await call<Me>("GET", "/me"));
    } catch (error) {
      const code = error instanceof ApiProblem ? error.problem.code : "";
      setMe(code === "sign_in_required" ? "signed-out" : code === "forbidden" ? "not-administrator" : "failed");
    }
  }, []);

  useEffect(() => {
    fetch("/admin/v1/sign-in")
      .then((reply) => (reply.ok ? reply.json() : Promise.reject(new Error(String(reply.status)))))
      .then(setProvider, () => setProvider("failed"));
  }, []);

  useEffect(() => {
    if (!provider || provider === "failed") return;
    if (location.pathname !== "/signed-in") return void load();
    finish(provider, new URLSearchParams(location.search), location.origin).then(
      (back) => {
        history.replaceState(null, "", back);
        setRoute(back);
        void load();
      },
      () => {
        history.replaceState(null, "", "/");
        setRoute("/");
        setSignInFailed(true);
        setMe("signed-out");
      },
    );
  }, [provider, load]);

  const ended = useCallback(() => setMe("signed-out"), []);

  if (provider === "failed" || me === "failed") {
    return (
      <Gate>
        <p className="problem">{t.unavailable}</p>
        <button type="button" className="secondary" onClick={() => location.reload()}>
          {t.tryAgain}
        </button>
      </Gate>
    );
  }
  if (!provider || me === null) {
    return (
      <Gate>
        <div className="ring" role="status" aria-label={t.loading} />
      </Gate>
    );
  }
  if (me === "signed-out" || me === "not-administrator") {
    return (
      <Gate
        beside={
          <div className="gate-line">
            <p>{t.signInSteps}</p>
            <Calling label={t.track} />
          </div>
        }
      >
        <h1>{t.signInTitle}</h1>
        <p className="lead">{t.signInBody}</p>
        {signInFailed && <p className="problem">{t.signInFailed}</p>}
        {me === "not-administrator" && <p className="problem">{t.notAdministrator}</p>}
        <button
          type="button"
          className="primary large"
          onClick={() => {
            signOut();
            void begin(provider, route === "/signed-in" ? "/" : route);
          }}
        >
          {t.signIn}
        </button>
      </Gate>
    );
  }
  return <Console me={me} route={route} onEnded={ended} />;
}

function Console({ me, route, onEnded }: { me: Me; route: string; onEnded: () => void }) {
  const [tenants, setTenants] = useState<Tenant[] | null>(null);
  const [tenant, setTenant] = useState<string | null>(me.tenant_id);
  const [rows, setRows] = useState<Row[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [notice, setNotice] = useState(""); // what was just deleted, said on the organisation's page

  const guard = useCallback(
    (error: unknown) => {
      if (error instanceof ApiProblem && error.problem.code === "sign_in_required") onEnded();
      // The API's own words for a refusal it explains (too many requests); otherwise the plain unavailable note.
      else setFailed(error instanceof ApiProblem && error.problem.code === "rate_limited" ? error.problem.message : t.unavailable);
    },
    [onEnded],
  );

  useEffect(() => {
    // A link to a widget opens in that widget's organisation; otherwise the one chosen last in this browser.
    const linked = /^\/widgets\/([\w-]+)/.exec(location.pathname)?.[1];
    const owner = linked && linked !== "new"
      ? call<Draft>("GET", `/widgets/${linked}/draft`).then((draft) => draft.document.tenant_id, () => null)
      : Promise.resolve(null);
    Promise.all([call<Tenant[]>("GET", "/tenants"), owner]).then(([found, theirs]) => {
      setTenants(found);
      const kept = theirs ?? remembered(TENANT);
      setTenant((chosen) => chosen ?? found.find((one) => one.tenant_id === kept)?.tenant_id ?? found[0]?.tenant_id ?? null);
    }, guard);
  }, [guard]);

  const choose = useCallback((chosen: string | null) => {
    setTenant(chosen);
    try {
      if (chosen) localStorage.setItem(TENANT, chosen);
    } catch {
      // not remembered; the choice still holds for this visit
    }
  }, []);

  useEffect(() => {
    if (route !== "/") setNotice("");
  }, [route]);

  const refresh = useCallback(() => {
    if (tenant) void call<Row[]>("GET", `/tenants/${tenant}/widgets`).then(setRows, guard);
  }, [tenant, guard]);

  useEffect(() => {
    setRows(null);
    refresh();
  }, [refresh]);

  const [, widgetId, station] = /^\/widgets\/([\w-]+)(?:\/([\w-]+))?/.exec(route) ?? [];
  const row = rows?.find((one) => one.widget_id === widgetId);

  return (
    <>
      <header className="top board">
        <div className="top-in">
          <a className="mark" href="/" onClick={onRoute("/")}>
            {t.product} <span>{t.console}</span>
          </a>
          <div className="tenant">
            <span className="hidden">{t.organisation}</span>
            {me.role === "platform" && tenants && tenants.length > 1 ? (
              <select
                aria-label={t.organisation}
                value={tenant ?? ""}
                onChange={(event) => {
                  choose(event.target.value);
                  go("/");
                }}
              >
                {tenants.map((one) => (
                  <option key={one.tenant_id} value={one.tenant_id}>
                    {one.name}
                  </option>
                ))}
              </select>
            ) : (
              <output aria-label={t.organisation}>{tenants?.find((one) => one.tenant_id === tenant)?.name ?? ""}</output>
            )}
          </div>
          <ThemeSwitch />
          <Profile
            me={me}
            onSignOut={() => {
              signOut();
              onEnded();
            }}
          />
        </div>
      </header>
      <main>
        {failed ? (
          <div className="page">
            <div className="empty">
              <p className="problem" role="alert">
                {failed}
              </p>
              <button type="button" className="secondary" onClick={() => location.reload()}>
                {t.tryAgain}
              </button>
            </div>
          </div>
        ) : route === "/organisations/new" && me.role === "platform" ? (
          <NewOrganisation
            onCreated={(made) => {
              void call<Tenant[]>("GET", "/tenants").then(setTenants, guard);
              choose(made.tenant_id);
              go("/");
            }}
            onProblem={guard}
          />
        ) : !tenants || (tenant && !rows) ? (
          <div className="page">
            <div className="ring" role="status" aria-label={t.loading} />
          </div>
        ) : !tenant || !rows ? (
          <div className="page">
            <div className="empty">
              <h1>{t.noOrganisations}</h1>
              {me.role === "platform" && (
                <>
                  <p className="lead">{t.firstOrganisation}</p>
                  <a className="primary" href="/organisations/new" onClick={onRoute("/organisations/new")}>
                    <Glyph path={ICON.plus} />
                    {t.newOrganisation}
                  </a>
                </>
              )}
              <output aria-live="polite" className="note">
                {notice}
              </output>
            </div>
          </div>
        ) : widgetId === "new" && me.role !== "viewer" ? (
          <NewWidget
            key={tenant}
            tenant={tenant}
            open={station}
            onCreated={(id) => {
              refresh();
              go(`/widgets/${id}/look`);
            }}
            onProblem={guard}
          />
        ) : row ? (
          <Widget
            key={row.widget_id}
            row={row}
            tenant={tenant}
            gateway={me.gateway}
            readOnly={me.role === "viewer"}
            open={station}
            onSaved={refresh}
            onDeleted={(title) => {
              refresh();
              go("/");
              setNotice(t.deleted(title));
            }}
            onProblem={guard}
          />
        ) : (
          <Home
            platform={me.role === "platform"}
            canEdit={me.role !== "viewer"}
            tenants={tenants}
            tenant={tenant}
            rows={rows}
            onChoose={choose}
            onProblem={guard}
          >
            <output aria-live="polite" className="note">
              {notice}
            </output>
            {me.role === "platform" &&
              (rows.length ? (
                <p className="hint">{t.deleteOrganisationFirst(rows.length)}</p>
              ) : (
                <Deletion
                  key={tenant}
                  title={t.deleteOrganisationTitle}
                  name={tenants.find((one) => one.tenant_id === tenant)?.name ?? tenant}
                  consequences={t.deleteOrganisationHint}
                  action={t.deleteOrganisation}
                  onDelete={async () => {
                    const name = tenants.find((one) => one.tenant_id === tenant)?.name ?? tenant;
                    await call("DELETE", `/tenants/${tenant}`);
                    const left = await call<Tenant[]>("GET", "/tenants");
                    setTenants(left);
                    choose(left[0]?.tenant_id ?? null);
                    setNotice(t.deleted(name));
                  }}
                  onProblem={guard}
                />
              ))}
          </Home>
        )}
      </main>
    </>
  );
}

export function standing(row: Row): string {
  if (row.version === null) return t.notLive;
  return row.unpublished ? `${t.live(row.version)} · ${t.unpublished}` : t.live(row.version);
}

/** One stop on the line: its marker, its name as the control that opens it, one line on what it holds, and its
 *  settings when open. The last stop's marker is the lamp itself. A stop not yet reachable cannot be opened. */
function Step(props: {
  station: Station;
  number: number;
  open: boolean;
  says: ReactNode;
  meta: string;
  lamp?: State;
  locked?: string; // why it cannot be opened yet
  onOpen: () => void;
  children?: ReactNode;
}) {
  const { station, number, open, says, meta, lamp, locked, onOpen, children } = props;
  const panel = useId();
  return (
    <li className={`step ${station.state}${open ? " open" : ""}${locked ? " locked" : ""}`}>
      <div className="step-head">
        <span className={lamp ? "stop end" : "stop"} aria-hidden="true">
          {lamp ? <Lamp state={lamp} /> : station.state === "done" ? <Glyph path={ICON.check} /> : number}
        </span>
        <h2 id={open ? "stop-title" : undefined} tabIndex={open ? -1 : undefined}>
          {/* An open stop stays open until another is opened, so its own control is marked as not pressable. */}
          <button
            type="button"
            aria-expanded={open}
            aria-controls={open ? panel : undefined}
            aria-current={station.state === "now" ? "step" : undefined}
            aria-disabled={open || Boolean(locked) || undefined}
            title={locked}
            onClick={() => !open && !locked && onOpen()}
          >
            {t.station[station.id]}
            <span className="hidden">{t.stepState[station.state]}</span>
          </button>
        </h2>
        <p className="says">{says}</p>
        {!open && (
          <span className="step-meta" aria-hidden="true">
            {meta}
            {!locked && <Glyph path={ICON.down} />}
          </span>
        )}
      </div>
      {open && (
        <div className="step-body" id={panel}>
          {children}
        </div>
      )}
    </li>
  );
}

/** Brings the open stop to the top of the window, under the board line, and gives its name the focus. */
function arrive() {
  const title = window.document.getElementById("stop-title");
  title?.closest(".step")?.scrollIntoView({ block: "start" });
  title?.focus({ preventScroll: true });
}

/** When another stop opens, it is brought into view. Not on arriving at the page, which starts at its top. */
function useArrival(open: string | undefined) {
  const arrived = useRef(false);
  useEffect(() => {
    if (!arrived.current) return void (arrived.current = true);
    arrive();
  }, [open]);
}

/** The editor of one of the three stops that are forms, over a copy of the document. */
function StationEditor(props: {
  station: StationId;
  tenant: string;
  document: WidgetDocument;
  onChange: (document: WidgetDocument) => void;
  readOnly: boolean;
  onProblem: (error: unknown) => void;
}) {
  const { station, tenant, document, onChange, readOnly, onProblem } = props;
  if (station === "agent") {
    return (
      <AgentEditor
        tenant={tenant}
        value={document.agent_profile}
        onChange={(agent_profile) => onChange({ ...document, agent_profile })}
        readOnly={readOnly}
        onProblem={onProblem}
      />
    );
  }
  if (station === "look") {
    return (
      <LookEditor
        value={document.public as Look}
        tenant={tenant}
        signedIn={document.sign_in !== "anonymous"}
        onChange={(look) => onChange({ ...document, public: look })}
        readOnly={readOnly}
      />
    );
  }
  return (
    <SignInEditor
      tenant={tenant}
      signIn={document.sign_in}
      identity={document.identity ?? null}
      onChange={(sign_in, identity) => onChange({ ...document, sign_in, identity })}
      readOnly={readOnly}
      onProblem={onProblem}
    />
  );
}

/** What stops a stop's settings from going on: checked here first, then again by the API. */
function missing(station: StationId, document: WidgetDocument): string | null {
  if (station === "agent") return document.agent_profile ? null : t.agentMissing;
  if (station === "look") return document.public.title?.trim() ? null : t.titleMissing;
  if (station === "sign-in" && document.sign_in !== "anonymous") {
    const identity = document.identity;
    return identity?.issuer.trim() ? null : t.signInMissing;
  }
  return null;
}

/** A save's refusal, in the console's words: every fault in the draft, or someone else's change first. */
function refusal(error: unknown): { faults: string[]; conflict: boolean } | null {
  if (!(error instanceof ApiProblem)) return null;
  if (error.problem.code === "conflict") return { faults: [], conflict: true };
  if (error.problem.code === "invalid_request") return { faults: error.problem.faults ?? [error.problem.message], conflict: false };
  return null;
}

function who(document: WidgetDocument): string {
  return document.sign_in === "anonymous" ? t.anyone : document.sign_in === "signed_in" ? t.signedInOnly : t.both;
}

function Widget(props: {
  row: Row;
  tenant: string;
  gateway: string | null;
  readOnly: boolean;
  open?: string;
  onSaved: () => void;
  onDeleted: (title: string) => void;
  onProblem: (error: unknown) => void;
}) {
  const { row, tenant, gateway, readOnly, open, onSaved, onDeleted, onProblem } = props;
  const [draft, setDraft] = useState<Draft | null>(null);
  const [edits, setEdits] = useState<WidgetDocument | null>(null); // the open stop's unsaved changes
  const [liveRead, setLiveRead] = useState<{ version: number; document: WidgetDocument } | null>(null);
  const [faults, setFaults] = useState<string[]>([]);
  const [conflict, setConflict] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const wide = useMedia(WIDE);
  useArrival(open);
  // Another stop opened, by whatever road (a row, the board line, the browser's back): what was typed and not
  // saved in the last one is let go, with its notes.
  useEffect(() => {
    setEdits(null);
    setFaults([]);
    setSaved(false);
  }, [open]);

  const load = useCallback(() => {
    void call<Draft>("GET", `/widgets/${row.widget_id}/draft`).then((found) => {
      setDraft(found);
      setEdits(null);
      setConflict(false);
    }, onProblem);
  }, [row.widget_id, onProblem]);
  useEffect(load, [load]);

  // What visitors see now, to count the changes that wait: read again whenever another version goes live.
  useEffect(() => {
    if (row.version === null) return;
    void call<{ version: number; document: WidgetDocument }>("GET", `/widgets/${row.widget_id}/versions/${row.version}`).then(setLiveRead, onProblem);
  }, [row.widget_id, row.version, onProblem]);

  if (!draft) {
    return (
      <div className="page">
        <div className="ring" role="status" aria-label={t.loading} />
      </div>
    );
  }
  const document = draft.document;
  const edited = edits ?? document;
  const liveDocument = liveRead?.version === row.version ? liveRead.document : null; // never an earlier version's
  const state = stateOf(row);
  const track = stations({
    set: inPlace({ version: row.version, revision: draft.revision, sites: document.allowed_domains.length }),
    version: row.version,
    unpublished: row.unpublished || row.version === null,
    signedIn: document.sign_in !== "anonymous",
  });
  const feedback = open === "feedback";
  const now = track.find((one) => one.state === "now")?.id;
  const asked = open === "sites" ? "install" : open; // an address from before the sites moved to this stop
  // A widget in setup opens at its next stop; one that is live and settled opens as a summary of all five.
  const shown = feedback ? undefined : (track.find((one) => one.id === asked)?.id ?? now);
  const changed = JSON.stringify(edited) !== JSON.stringify(document);
  const pending = liveDocument ? changes(liveDocument, document) : [];
  const address = (id: StationId) => `/widgets/${row.widget_id}/${id}`;
  const openStation = (id: StationId) => go(address(id));

  /** Saves the document as the draft's next revision; false when it was refused, with the reasons shown. */
  async function put(edits: WidgetDocument): Promise<boolean> {
    // The console keeps one image, the assistant's picture. A logo address stored before that is cleared here, so
    // none can come back unseen once the picture is removed; Go live names the change.
    const sent = { ...edits, public: { ...edits.public, logo_url: null } };
    setSaving(true);
    try {
      const { revision } = await call<{ revision: number }>("PUT", `/widgets/${row.widget_id}/draft`, { revision: draft!.revision, document: sent });
      setDraft({ revision, document: sent });
      setEdits(null);
      setFaults([]);
      setSaved(true);
      onSaved();
      return true;
    } catch (error) {
      const refused = refusal(error);
      if (!refused) onProblem(error);
      else {
        setFaults(refused.faults);
        setConflict(refused.conflict);
      }
      return false;
    } finally {
      setSaving(false);
    }
  }

  async function save(): Promise<boolean> {
    const sent = { ...edited, public: { ...edited.public, suggested_prompts: edited.public.suggested_prompts?.filter(Boolean) } };
    const gap = shown ? missing(shown, sent) : null;
    if (gap) {
      setFaults([gap]);
      return false;
    }
    return put(sent);
  }

  const trouble = (
    <>
      <Faults faults={faults} />
      {conflict && (
        <p className="problem" role="alert">
          {t.conflict}{" "}
          <button type="button" className="secondary" onClick={load}>
            {t.reload}
          </button>
        </p>
      )}
    </>
  );

  /** One line on what a stop holds, shown while it is closed. */
  const look = document.public;
  const holds: Record<StationId, ReactNode> = {
    agent: t.answersFrom(document.agent_profile),
    "sign-in": `${who(document)}${
      document.identity ? ` ${document.identity.secret ? t.sharedSecret(document.identity.secret) : t.provider(document.identity.issuer)}` : ""
    }`,
    look: (
      <>
        <span className="swatch" style={{ background: look.brand_color }} />
        {look.brand_color} · {t.lookSummary(look.suggested_prompts?.length ?? 0)}
      </>
    ),
    install: document.allowed_domains.length ? `${t.sites(document.allowed_domains.length)}: ${document.allowed_domains.join(", ")}` : t.noSites,
    live: standing(row),
  };

  function body(station: Station): ReactNode {
    const id = station.id;
    if (id === "install") {
      return (
        <Install
          widgetId={row.widget_id}
          gateway={gateway}
          document={document}
          state={state}
          readOnly={readOnly}
          saving={saving}
          saved={saved}
          trouble={trouble}
          onSites={(allowed_domains) => put({ ...document, allowed_domains })}
          onContinue={() => openStation("live")}
        />
      );
    }
    if (id === "live") {
      return (
        <GoLive
          widgetId={row.widget_id}
          title={row.title}
          onDeleted={() => onDeleted(row.title)}
          live={row.version}
          liveDocument={liveDocument}
          revision={draft!.revision}
          document={document}
          readOnly={readOnly}
          onOpenSites={() => openStation("install")}
          onChanged={() => {
            onSaved();
            load();
          }}
          onProblem={onProblem}
        />
      );
    }
    const after = track[track.indexOf(station) + 1]!.id;
    return (
      <div className="form">
        {readOnly && <p className="note">{t.readOnly}</p>}
        <StationEditor
          station={id}
          tenant={tenant}
          document={edited}
          onChange={(next) => {
            setEdits(next);
            setSaved(false);
          }}
          readOnly={readOnly}
          onProblem={onProblem}
        />
        {id === "look" && !wide && <Preview look={edited.public as Look} widgetId={row.widget_id} />}
        {trouble}
        {!readOnly && (
          <div className="actions">
            {/* Save while anything is unsaved; once all is saved, the way on to the next stop. */}
            {changed ? (
              <button type="button" className="primary" disabled={saving} onClick={() => void save()}>
                {saving ? t.saving : t.save}
              </button>
            ) : (
              <button
                type="button"
                className="primary"
                disabled={saving}
                // A look never saved counts as done once it is, so going on from it saves it as it stands.
                onClick={async () => (station.state === "done" || (await save())) && openStation(after)}
              >
                {t.continueTo(t.station[after])}
              </button>
            )}
            <output aria-live="polite" className="note">
              {saved && !changed ? t.saved : ""}
            </output>
          </div>
        )}
      </div>
    );
  }

  const left = track.filter((one) => one.state !== "done");
  const next: { says: string; to?: StationId; label?: string } =
    state === "live"
      ? { says: t.bandLive(row.version!) }
      : state === "waiting"
        ? { says: pending.length ? t.bandWaiting(row.version!, pending.length) : t.bandWaitingPlain(row.version!), to: "live", label: t.reviewAndPublish }
        : now === "live"
          ? { says: t.bandReady, to: "live", label: t.station.live }
          : { says: t.bandSetup(left.length, timeLeft(track)), to: now, label: t.continueSetup };

  return (
    <>
      <Band label={t.status}>
        <Standing state={state} words={t.standing} />
        <p className="says" aria-live="polite">
          {next.says}
        </p>
        {/* The one next thing. When its stop is already open, further down the page, it is brought back into view. */}
        {next.to && (
          <a
            className="primary"
            href={address(next.to)}
            onClick={(event) => {
              if (next.to !== shown) return onRoute(address(next.to!))(event);
              event.preventDefault();
              arrive();
            }}
          >
            {next.label}
            <Glyph path={ICON.on} />
          </a>
        )}
      </Band>
      <div className="page">
        <a className="back" href="/" onClick={onRoute("/")}>
          <Glyph path={ICON.back} />
          {t.allWidgets}
        </a>
        <h1>{row.title}</h1>
        <nav className="views" aria-label={t.widgetViews}>
          {[
            { label: t.setUp, href: `/widgets/${row.widget_id}`, current: !feedback },
            { label: t.feedback, href: `/widgets/${row.widget_id}/feedback`, current: feedback },
          ].map(({ label, href, current }) => (
            <a key={href} href={href} aria-current={current ? "page" : undefined} onClick={onRoute(href)}>
              {label}
            </a>
          ))}
        </nav>
        {feedback ? (
          <FeedbackView widgetId={row.widget_id} onProblem={onProblem} />
        ) : (
          <div className="route">
            <ol className="journey" aria-label={t.track}>
              {track.map((one, index) => (
                <Step
                  key={one.id}
                  station={one}
                  number={index + 1}
                  open={one.id === shown}
                  says={one.id === shown || one.state !== "done" ? t.stationIntro[one.id] : holds[one.id]}
                  meta={one.state !== "done" ? t.minutes(one.minutes) : one.id === "live" ? t.versionsTitle : readOnly ? t.view : t.change}
                  lamp={one.id === "live" ? state : undefined}
                  onOpen={() => openStation(one.id)}
                >
                  {one.id === shown && body(one)}
                </Step>
              ))}
            </ol>
            {wide && <Preview look={edited.public as Look} widgetId={row.widget_id} />}
          </div>
        )}
      </div>
    </>
  );
}

const BLANK: WidgetDocument = {
  tenant_id: "",
  public: {},
  allowed_domains: [],
  sign_in: "anonymous",
  agent_profile: "",
  identity: null,
};
const FIRST: StationId[] = ["agent", "sign-in"]; // what a new widget is asked before its draft is made

/** A new widget: its title, its agent and who may chat are gathered here, then the draft is made and the line goes
 *  on at Look. Its sites wait for the stop before Go live. Only the next stop is open. */
function NewWidget(props: { tenant: string; open?: string; onCreated: (widgetId: string) => void; onProblem: (error: unknown) => void }) {
  const { tenant, open, onCreated, onProblem } = props;
  const [title, setTitle] = useState("");
  const [document, setDocument] = useState<WidgetDocument>({ ...BLANK, tenant_id: tenant });
  const [set, setSet] = useState<StationId[]>([]);
  const [faults, setFaults] = useState<string[]>([]);
  const [creating, setCreating] = useState(false);
  const titleId = useId();
  const wide = useMedia(WIDE);
  useArrival(open);

  const track = stations({ set, version: null, unpublished: true, signedIn: document.sign_in !== "anonymous" });
  const next = track.find((one) => one.state === "now")?.id ?? "agent";
  const reachable = (id: StationId) => FIRST.includes(id) && (set.includes(id) || id === next);
  const shown = track.find((one) => one.id === open && reachable(one.id))?.id ?? (reachable(next) ? next : "sign-in");

  const appearance: Look = {
    title: title.trim(),
    welcome_message: null,
    suggested_prompts: [],
    ai_notice: null,
    brand_color: "#0047AB", // the design language's primary, until the customer chooses their own
    logo_url: null,
    color_scheme: "auto",
    launcher_position: "bottom-right",
    history_enabled: document.sign_in !== "anonymous",
  };

  async function carryOn() {
    const gap = !title.trim() ? t.nameMissing : missing(shown, document);
    if (gap) return setFaults([gap]);
    setFaults([]);
    if (shown !== "sign-in") {
      setSet([...new Set([...set, shown])]);
      return go("/widgets/new/sign-in");
    }
    setCreating(true);
    try {
      const { identity, ...rest } = document;
      const made = await call<{ widget_id: string }>("POST", `/tenants/${tenant}/widgets`, {
        document: { ...rest, ...(document.sign_in === "anonymous" ? {} : { identity }), public: appearance },
      });
      onCreated(made.widget_id);
    } catch (error) {
      const refused = refusal(error);
      if (!refused) return onProblem(error);
      setFaults(refused.faults);
    } finally {
      setCreating(false);
    }
  }

  return (
    <>
      <Band label={t.status}>
        <Standing state="setup" words={t.standing} />
        <p className="says">
          {t.timeLeft(timeLeft(track))}. {t.bandNew}
        </p>
      </Band>
      <div className="page">
        <a className="back" href="/" onClick={onRoute("/")}>
          <Glyph path={ICON.back} />
          {t.allWidgets}
        </a>
        <h1>{t.newTitle}</h1>
        <div className="field title">
          <label htmlFor={titleId}>{t.nameLabel}</label>
          <p className="hint">{t.nameHint}</p>
          <input id={titleId} type="text" value={title} maxLength={80} onChange={(event) => setTitle(event.target.value)} />
        </div>
        <div className="route">
          <ol className="journey" aria-label={t.track}>
            {track.map((one, index) => (
              <Step
                key={one.id}
                station={one}
                number={index + 1}
                open={one.id === shown}
                // The agent, once chosen, is summed up as it is on a saved widget's page.
                says={one.id === "agent" && one.state === "done" && one.id !== shown ? t.answersFrom(document.agent_profile) : t.stationIntro[one.id]}
                meta={one.state === "done" ? t.change : t.minutes(one.minutes)}
                lamp={one.id === "live" ? "setup" : undefined}
                locked={reachable(one.id) ? undefined : FIRST.includes(one.id) ? t.notYet : t.afterDraft}
                onOpen={() => go(`/widgets/new/${one.id}`)}
              >
                {one.id === shown && (
                  <div className="form">
                    <StationEditor station={shown} tenant={tenant} document={document} onChange={setDocument} readOnly={false} onProblem={onProblem} />
                    <Faults faults={faults} />
                    <div className="actions">
                      <button type="button" className="primary" disabled={creating} onClick={() => void carryOn()}>
                        {shown === "sign-in" ? (creating ? t.creating : t.create) : t.continue}
                      </button>
                    </div>
                  </div>
                )}
              </Step>
            ))}
          </ol>
          {wide && <Preview look={appearance} widgetId="" />}
        </div>
      </div>
    </>
  );
}
