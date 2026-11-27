import { expect, test } from "vitest";

import { inPlace, stations, timeLeft } from "../src/track";

const states = (track: ReturnType<typeof stations>) => track.map((station) => `${station.id}:${station.state}`);

test("a new widget starts at the agent, with the whole journey's minutes left", () => {
  const track = stations({ set: [], version: null, unpublished: false, signedIn: false });

  expect(states(track)).toEqual(["agent:now", "sign-in:next", "look:next", "install:next", "live:next"]);
  expect(timeLeft(track)).toBe(19);
});

test("a widget for signed-in visitors takes longer to set up and to install", () => {
  expect(timeLeft(stations({ set: [], version: null, unpublished: false, signedIn: true }))).toBe(41);
});

test("the sites are named at the stop before go-live, so a new draft has none and waits there once its look is saved", () => {
  const made = inPlace({ version: null, revision: 1, sites: 0 });
  const looked = inPlace({ version: null, revision: 2, sites: 0 });
  const sited = inPlace({ version: null, revision: 3, sites: 1 });
  const track = (set: typeof made) => stations({ set, version: null, unpublished: true, signedIn: false });

  expect(made).toEqual(["agent", "sign-in"]);
  expect(states(track(made)).slice(2)).toEqual(["look:now", "install:next", "live:next"]);
  expect(states(track(looked)).slice(2)).toEqual(["look:done", "install:now", "live:next"]);
  expect(states(track(sited)).slice(2)).toEqual(["look:done", "install:done", "live:now"]);
  expect([timeLeft(track(made)), timeLeft(track(looked)), timeLeft(track(sited))]).toEqual([11, 7, 2]);
});

test("a live widget is done; changes not published reopen go-live and nothing else", () => {
  const set = inPlace({ version: 3, revision: 0, sites: 1 });
  const live = stations({ set, version: 3, unpublished: false, signedIn: false });
  const changed = stations({ set, version: 3, unpublished: true, signedIn: false });

  expect(set).toEqual(["agent", "sign-in", "look", "install"]);
  expect([timeLeft(live), timeLeft(changed)]).toEqual([0, 2]);
  expect(states(changed)).toEqual(["agent:done", "sign-in:done", "look:done", "install:done", "live:now"]);
});
