// Small pieces every screen of the console uses: moving to a route, the line icons, the lamp and the board line.
import { type ReactNode, useEffect, useRef, useState } from "react";

/** Opens a route of the console without reloading the page. */
export function go(to: string) {
  history.pushState(null, "", to);
  dispatchEvent(new PopStateEvent("popstate"));
}

/** A link that moves within the console: a real address to open in a new tab, an in-page move on a plain click. */
export function onRoute(to: string) {
  return (event: { preventDefault(): void; metaKey: boolean; ctrlKey: boolean; shiftKey: boolean }) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    go(to);
  };
}

/** A line icon on a 24 grid, drawn in the text colour; always beside words or under an accessible name. */
export function Glyph({ path }: { path: string }) {
  return (
    <svg className="glyph" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

export const ICON = {
  plus: "M12 5v14M5 12h14",
  check: "M5 12.5l4.5 4.5L19 7.5",
  cross: "M6.5 6.5l11 11M17.5 6.5l-11 11",
  back: "M14.5 6 8.5 12l6 6",
  on: "M9.5 6l6 6-6 6",
  down: "M6 9.5l6 6 6-6",
  person: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4.5 20.5a7.5 7.5 0 0 1 15 0",
  out: "M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10",
  chat: "M20 11.5a7.5 7.5 0 0 1-11.1 6.6L4 19.5l1.4-4.6A7.5 7.5 0 1 1 20 11.5z", // the launcher's own glyph (web/loader)
};

export type State = "live" | "waiting" | "setup";

/** The lamp: lit for live, half lit for changes waiting, dark for not live. Its word always sits beside it. */
export function Lamp({ state }: { state: State }) {
  return <i className={`lamp ${state}`} aria-hidden="true" />;
}

/** Whether visitors can see a widget, in the board's fixed cell: lamp and word, and a second cell while changes wait.
 *  The cell turns over when its state changes, as a board's flap does, and never when the page first shows it. */
export function Standing({ state, live, notLive, waiting }: { state: State; live: string; notLive: string; waiting: string }) {
  const before = useRef(state);
  const [turned, setTurned] = useState(false);
  useEffect(() => {
    if (before.current === state) return;
    before.current = state;
    setTurned(true);
  }, [state]);
  return (
    <span className={turned ? "standing turned" : "standing"} onAnimationEnd={() => setTurned(false)}>
      <span className="cell">
        <Lamp state={state === "setup" ? "setup" : "live"} />
        {state === "setup" ? notLive : live}
      </span>
      {state === "waiting" && (
        <span className="cell">
          <Lamp state="waiting" />
          {waiting}
        </span>
      )}
    </span>
  );
}

/** The board line under the top bar: what stands, in the same place on every page. */
export function Band({ label, children }: { label: string; children: ReactNode }) {
  return (
    <section className="band board" aria-label={label}>
      <div className="band-in">{children}</div>
    </section>
  );
}

/** Whether a media query holds, kept up to date. False where the browser cannot say. */
export function useMedia(query: string): boolean {
  const [holds, setHolds] = useState(() => typeof matchMedia === "function" && matchMedia(query).matches);
  useEffect(() => {
    if (typeof matchMedia !== "function") return;
    const media = matchMedia(query);
    const follow = () => setHolds(media.matches);
    follow();
    media.addEventListener("change", follow);
    return () => media.removeEventListener("change", follow);
  }, [query]);
  return holds;
}
