// The setup journey (the console's direction contract): every widget is one line of five stops to go-live, each
// signed with the minutes it takes, and the line signs the time left. The sites are named at the stop where the
// code goes on those sites, the last before Go live.

export type StationId = "agent" | "sign-in" | "look" | "install" | "live";
export type Station = { id: StationId; minutes: number; state: "done" | "now" | "next" };

export type Standing = {
  /** The stops whose settings are in place: a draft has the agent and who may chat, the look once saved, and
   *  the sites once one is named. */
  set: StationId[];
  /** The live version, if published. */
  version: number | null;
  /** The draft holds changes visitors do not see yet. */
  unpublished: boolean;
  /** Visitors sign in: the sign-in settings and the install take longer (a backend endpoint on the portal). */
  signedIn: boolean;
};

export const ORDER: StationId[] = ["agent", "sign-in", "look", "install", "live"];

export function minutes(id: StationId, signedIn: boolean): number {
  return { agent: 5, "sign-in": signedIn ? 8 : 3, look: 4, install: signedIn ? 22 : 5, live: 2 }[id];
}

export function stations({ set, version, unpublished, signedIn }: Standing): Station[] {
  const done = (id: StationId) => (id === "live" ? version !== null && !unpublished : set.includes(id));
  const first = ORDER.find((id) => !done(id));
  return ORDER.map((id) => ({
    id,
    minutes: minutes(id, signedIn),
    state: done(id) ? "done" : id === first ? "now" : "next",
  }));
}

/** Minutes of the stops not yet done: the time left to go-live. */
export const timeLeft = (track: Station[]) =>
  track.filter((station) => station.state !== "done").reduce((sum, station) => sum + station.minutes, 0);

/** The stops a widget's own settings show as in place. A live widget has them all. */
export function inPlace(widget: { version: number | null; revision: number; sites: number }): StationId[] {
  const live = widget.version !== null;
  return [
    "agent",
    "sign-in",
    ...(live || widget.revision > 1 ? (["look"] as const) : []), // a new draft's look is not done until saved
    ...(live || widget.sites > 0 ? (["install"] as const) : []),
  ];
}
