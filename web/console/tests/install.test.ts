import { expect, test } from "vitest";

import { verdict } from "../src/install";

const page = { check: "page" as const, ok: true, detail: "https://www.example.ac.uk/" };
const script = { check: "script" as const, ok: true, detail: null };
const policy = { check: "policy" as const, ok: true, detail: null };
const live = { check: "live" as const, ok: true, detail: null };
const notLive = { ...live, ok: false, detail: "this widget is not live yet; publish it on Go live" };

test("a page with the tag shows the assistant only once the widget is live for its site", () => {
  expect(verdict([page, script, policy, live], true)).toBe("shows");
  expect(verdict([page, script, policy, notLive], false)).toBe("notLive"); // three ticks, and still nothing to see
  expect(verdict([page, script, policy, notLive], true)).toBe("waiting"); // live, but this site is only in the draft
});

test("anything wrong with the page itself comes first, live or not", () => {
  expect(verdict([page, { ...script, ok: false }, policy, notLive], false)).toBe("fix");
  expect(verdict([{ ...page, ok: false }, live], true)).toBe("fix");
  expect(verdict([{ ...page, ok: false }], true)).toBe("fix"); // the check itself could not run
});
