// The console's home (route /): where things stand, and the next thing to do. The board line counts the
// organisation's widgets by state; under it each widget is a row with its state in the same first cell. A platform
// administrator also sees every organisation's widgets by state, picks one to work in, and can make an organisation.
import { type ReactNode, useEffect, useState } from "react";

import { call } from "./api";
import { strings as t } from "./strings";
import { minutes, ORDER } from "./track";
import { Band, Glyph, ICON, onRoute, Standing, type State } from "./ui";

export type Tenant = { tenant_id: string; name: string };
export type Row = {
  widget_id: string;
  title: string;
  version: number | null;
  unpublished: boolean;
  draft?: { updated_at: string; updated_by: string } | null;
};
export type Counts = Record<State, number>;

const STATES: State[] = ["live", "waiting", "setup"]; // the bars' fixed order, so position tells them apart too
const SHOWN = 8;

export const stateOf = (row: Row): State => (row.version === null ? "setup" : row.unpublished ? "waiting" : "live");

export function countsOf(rows: Row[]): Counts {
  const counts: Counts = { live: 0, waiting: 0, setup: 0 };
  for (const row of rows) counts[stateOf(row)] += 1;
  return counts;
}

export function Home(props: {
  platform: boolean;
  canEdit: boolean;
  tenants: Tenant[];
  tenant: string;
  rows: Row[];
  onChoose: (tenant: string) => void;
  onProblem: (error: unknown) => void;
  children?: ReactNode; // what follows the lists: the notice, deleting an empty organisation
}) {
  const { platform, canEdit, tenants, tenant, rows, onChoose, onProblem, children } = props;
  const [others, setOthers] = useState<Record<string, Counts> | null>(null);
  const [everyOne, setEveryOne] = useState(false);

  useEffect(() => {
    if (!platform) return;
    // Every organisation's counts in one call (the admin API's overview), however many organisations there are.
    call<(Counts & { tenant_id: string })[]>("GET", "/overview").then(
      (found) => setOthers(Object.fromEntries(found.map(({ tenant_id, ...each }) => [tenant_id, each]))),
      onProblem,
    );
  }, [platform, tenants, onProblem]);

  const name = tenants.find((one) => one.tenant_id === tenant)?.name ?? tenant;
  const counts = countsOf(rows);
  // The organisation open here counts from its own widget list, so a change shows at once.
  const countsFor = (id: string): Counts => (id === tenant ? counts : (others?.[id] ?? { live: 0, waiting: 0, setup: 0 }));
  const sum = (each: Counts) => each.live + each.waiting + each.setup;
  const most = Math.max(1, ...tenants.map((one) => sum(countsFor(one.tenant_id))));
  // The busiest first; past SHOWN of them, the rest wait behind a button (the open one always shows).
  const ranked = [...tenants].sort((x, y) => sum(countsFor(y.tenant_id)) - sum(countsFor(x.tenant_id)));
  const shown = everyOne ? ranked : ranked.filter((one, index) => index < SHOWN || one.tenant_id === tenant);
  const newWidget = canEdit && (
    <a className="primary" href="/widgets/new" onClick={onRoute("/widgets/new")}>
      <Glyph path={ICON.plus} />
      {t.newWidget}
    </a>
  );

  return (
    <>
      <Band label={t.status}>
        <dl className="counts" aria-label={t.atAGlance}>
          {platform && <Figure label={t.organisations} value={tenants.length} />}
          <Figure label={t.widgets} value={rows.length} />
          {STATES.map((state) => (
            <Figure key={state} label={t.states[state]} value={counts[state]} state={state} />
          ))}
        </dl>
      </Band>
      <div className="page home">
        <h1>{name}</h1>
        <p className="sub">{t.organisationFacts(rows.length, tenant)}</p>

        <div className={platform ? "lists two" : "lists"}>
          <section className="list" aria-label={t.widgetsIn(name)}>
            <div className="list-head">
              <h2>{t.widgetsIn(name)}</h2>
              {rows.length > 0 && newWidget}
            </div>
            {rows.length ? (
              <ul className="widgets">
                {rows.map((row) => {
                  const state = stateOf(row);
                  return (
                    <li key={row.widget_id}>
                      <a href={`/widgets/${row.widget_id}`} onClick={onRoute(`/widgets/${row.widget_id}`)}>
                        <Standing state={state} words={t.standing} />
                        <b>{row.title}</b>
                        <small>
                          {row.version === null ? t.draftOnly : t.version(row.version)}
                          {row.draft && ` · ${t.lastChanged(row.draft.updated_at, row.draft.updated_by)}`}
                        </small>
                        <span className={state === "live" ? "onward bare" : "onward"} aria-hidden="true">
                          {state !== "live" && t.nextFor[state]}
                          <Glyph path={ICON.on} />
                        </span>
                      </a>
                    </li>
                  );
                })}
              </ul>
            ) : (
              // Nothing yet: what making one involves, as the line a widget's own page draws.
              <div className="first">
                <p className="lead">
                  {t.noWidgets} {canEdit ? t.firstWidget : t.noWidgetsViewer}
                </p>
                {newWidget}
                <Calling label={t.track} />
              </div>
            )}
          </section>

          {platform && (
            <section className="list" aria-label={t.organisations}>
              <div className="list-head">
                <h2>{t.organisations}</h2>
                <a className="secondary" href="/organisations/new" onClick={onRoute("/organisations/new")}>
                  <Glyph path={ICON.plus} />
                  {t.newOrganisation}
                </a>
              </div>
              {others ? (
                <ul className="organisations">
                  {shown.map((one) => {
                    const each = countsFor(one.tenant_id);
                    const total = sum(each);
                    return (
                      <li key={one.tenant_id}>
                        <button type="button" aria-current={one.tenant_id === tenant ? "true" : undefined} onClick={() => onChoose(one.tenant_id)}>
                          <b>{one.name}</b>
                          <span className="bar" style={{ inlineSize: `${(total / most) * 100}%` }} aria-hidden="true">
                            {STATES.filter((state) => each[state]).map((state) => (
                              <i key={state} className={state} style={{ flexGrow: each[state] }} />
                            ))}
                          </span>
                          <small>{total ? STATES.filter((state) => each[state]).map((state) => t.stateCount(each[state], state)).join(" · ") : t.zeroWidgets}</small>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <div className="ring" role="status" aria-label={t.loading} />
              )}
              {others && shown.length < ranked.length && (
                <button type="button" className="quiet" onClick={() => setEveryOne(true)}>
                  {t.showAllOrganisations(ranked.length)}
                </button>
              )}
            </section>
          )}
        </div>
        {children}
      </div>
    </>
  );
}

/** The five stops every widget follows, with their minutes, drawn small where the line is only shown: an empty
 *  organisation and the sign-in page. Nothing on it is lit, because nothing is live. */
export function Calling({ label }: { label: string }) {
  return (
    <ol className="calling" aria-label={label}>
      {ORDER.map((id) => (
        <li key={id}>
          {t.station[id]}
          <small>{t.minutes(minutes(id, false))}</small>
        </li>
      ))}
    </ol>
  );
}

function Figure({ label, value, state }: { label: string; value: number; state?: State }) {
  return (
    <div className={state ? `figure ${state}` : "figure"}>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </div>
  );
}
