// The Go live stop (M9-T6), where the line ends: what the draft changes, publishing it as the next version, the
// history, comparing a version with the live one, making an earlier version live again, and deleting the widget.
// Publishing names the revision read, so a change someone else saved since is never published unseen.
import { useCallback, useEffect, useState } from "react";

import { ApiProblem, call } from "./api";
import type { WidgetDocument } from "./App";
import { Faults } from "./editors";
import { Deletion } from "./organisations";
import { strings as t } from "./strings";
import { Glyph, ICON, Lamp } from "./ui";

type Version = { version: number; published_at: string; published_by: string | null };
type Change = { path: string; from: unknown; to: unknown };

/** Every setting that differs between two documents, by its dotted path, as the admin API compares versions. */
export function changes(before: unknown, after: unknown, path = ""): Change[] {
  const isObject = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === "object" && !Array.isArray(value);
  if (isObject(before) && isObject(after)) {
    return [...new Set([...Object.keys(before), ...Object.keys(after)])]
      .sort()
      .flatMap((key) => changes(before[key], after[key], path ? `${path}.${key}` : key));
  }
  return JSON.stringify(before) === JSON.stringify(after) ? [] : [{ path, from: before, to: after }];
}

function shown(value: unknown): string {
  if (value === null || value === undefined || value === "" || (Array.isArray(value) && !value.length)) return t.nothing;
  if (typeof value === "boolean") return value ? t.yes : t.no;
  return Array.isArray(value) ? value.join(" · ") : typeof value === "object" ? JSON.stringify(value) : String(value);
}

function Changes({ list, before, after }: { list: Change[]; before: string; after: string }) {
  if (!list.length) return <p className="note">{t.noChanges}</p>;
  return (
    <table className="changes">
      <thead>
        <tr>
          <th scope="col">{t.setting}</th>
          <th scope="col">{before}</th>
          <th scope="col">{after}</th>
        </tr>
      </thead>
      <tbody>
        {list.map((change) => (
          <tr key={change.path}>
            <th scope="row">{t.settingName[change.path] ?? change.path}</th>
            <td data-label={before}>{shown(change.from)}</td>
            <td data-label={after}>{shown(change.to)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function GoLive(props: {
  widgetId: string;
  title: string;
  live: number | null;
  liveDocument: WidgetDocument | null; // what visitors see now; null until read, or while nothing is live
  revision: number;
  document: WidgetDocument;
  readOnly: boolean;
  onOpenSites: () => void;
  onChanged: () => void;
  onDeleted: () => void;
  onProblem: (error: unknown) => void;
}) {
  const { widgetId, title, live, liveDocument, revision, document, readOnly, onOpenSites, onChanged, onDeleted, onProblem } = props;
  const [versions, setVersions] = useState<Version[] | null>(null);
  const [compared, setCompared] = useState<{ version: number; list: Change[] } | null>(null);
  const [rollingBack, setRollingBack] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [faults, setFaults] = useState<string[]>([]);
  const [made, setMade] = useState<number | null>(null); // the version this page just made live

  const load = useCallback(async () => {
    try {
      setVersions(await call<Version[]>("GET", `/widgets/${widgetId}/versions`));
    } catch (error) {
      if (error instanceof ApiProblem && error.status === 404) setVersions([]);
      else onProblem(error);
    }
  }, [widgetId, onProblem]);
  useEffect(() => void load(), [load]);

  // Just after publishing, the widget's row and its live document are still being read again: until they are,
  // nothing is said about what waits, so a version already live is never offered for publishing.
  const reading = (made !== null && (live === null || live < made)) || (live !== null && !liveDocument);
  const version = reading && made !== null ? Math.max(made, live ?? 0) : live;
  const pending = liveDocument ? changes(liveDocument, document) : [];
  const unpublished = revision > 0 && (live === null || pending.length > 0);
  const siteless = !document.allowed_domains.length;

  async function act(run: () => Promise<{ version: number }>, done: (version: number) => string) {
    setBusy(true);
    setNote("");
    setFaults([]);
    try {
      const { version } = await run();
      setMade(version);
      setNote(done(version));
      setCompared(null);
      setRollingBack(null);
      await load();
      onChanged();
    } catch (error) {
      if (error instanceof ApiProblem && error.problem.code === "conflict") setNote(t.conflict);
      else if (error instanceof ApiProblem && error.problem.code === "invalid_request") {
        setNote(t.publishRefused);
        setFaults(error.problem.faults ?? []);
      } else onProblem(error);
    } finally {
      setBusy(false);
    }
  }

  async function compare(version: number) {
    if (compared?.version === version) return setCompared(null);
    try {
      const other = await call<{ document: WidgetDocument }>("GET", `/widgets/${widgetId}/versions/${version}`);
      setCompared({ version, list: changes(liveDocument ?? {}, other.document) });
    } catch (error) {
      onProblem(error);
    }
  }

  return (
    <div className="editor golive">
      <section className="liveness">
        {/* The lamp and its own words: live, live with changes waiting, or not live. */}
        <h3>
          <Lamp state={version === null ? "setup" : unpublished && !reading ? "waiting" : "live"} />
          {version === null ? t.notLive : unpublished && !reading ? `${t.live(version)} · ${t.unpublished}` : t.live(version)}
        </h3>
        {reading ? (
          <div className="ring" role="status" aria-label={t.loading} />
        ) : unpublished ? (
          <>
            <p className="lead">{live === null ? t.firstPublish : t.toPublish}</p>
            {live !== null && <Changes list={pending} before={t.liveNow} after={t.draft} />}
            {siteless ? (
              // Nothing goes live without a site: said here, with the way to the stop that names them.
              <p className="callout">
                <Glyph path={ICON.cross} />
                <span>{t.needsSite}</span>
                <button type="button" className="secondary" onClick={onOpenSites}>
                  {t.openStep(t.station.install)}
                </button>
              </p>
            ) : (
              !readOnly && (
                <div className="actions">
                  <button
                    type="button"
                    className="primary large"
                    disabled={busy}
                    onClick={() => void act(() => call("POST", `/widgets/${widgetId}/publish`, { revision }), t.published)}
                  >
                    {busy ? t.publishing : t.publish(live === null ? 1 : (versions?.[0]?.version ?? live) + 1)}
                  </button>
                </div>
              )
            )}
          </>
        ) : (
          <p className="lead">
            {t.upToDate} {liveDocument && t.liveOn(liveDocument.allowed_domains)}
          </p>
        )}
        <output aria-live="polite" className="note">
          {note}
        </output>
        <Faults faults={faults} />
      </section>
      {versions && versions.length > 0 && (
        <section>
          <h3>{t.versionsTitle}</h3>
          <ol className="versions">
            {versions.map((one, index) => (
              <li key={one.version}>
                <div className="line">
                  <span>
                    <b>{t.versionName(one.version)}</b> {index === 0 && <span className="chip">{t.liveNow}</span>}
                    <small>{t.publishedBy(one.published_by ?? t.someone, one.published_at)}</small>
                  </span>
                  {index > 0 && (
                    <span className="actions">
                      <button type="button" className="quiet" aria-expanded={compared?.version === one.version} onClick={() => void compare(one.version)}>
                        {t.compareWithLive}
                      </button>
                      {!readOnly &&
                        (rollingBack === one.version ? (
                          <>
                            <button
                              type="button"
                              className="secondary"
                              disabled={busy}
                              onClick={() =>
                                void act(() => call("POST", `/widgets/${widgetId}/rollback`, { version: one.version }), (made) => t.rolledBack(one.version, made))
                              }
                            >
                              {t.confirmRollback(one.version)}
                            </button>
                            <button type="button" className="quiet" onClick={() => setRollingBack(null)}>
                              {t.cancel}
                            </button>
                          </>
                        ) : (
                          <button type="button" className="quiet" onClick={() => setRollingBack(one.version)}>
                            {t.rollBack}
                          </button>
                        ))}
                    </span>
                  )}
                </div>
                {compared?.version === one.version && <Changes list={compared.list} before={t.liveNow} after={t.versionName(one.version)} />}
              </li>
            ))}
          </ol>
        </section>
      )}
      {!readOnly && (
        <Deletion
          title={t.deleteWidgetTitle}
          name={title}
          consequences={t.deleteWidgetHint}
          action={t.deleteWidget}
          onDelete={async () => {
            await call("DELETE", `/widgets/${widgetId}`);
            onDeleted();
          }}
          onProblem={onProblem}
        />
      )}
    </div>
  );
}
