import { describe, expect, it } from "vitest";
import { layout } from "./graph";
import { authHeaders } from "./api";

describe("layout", () => {
  it("places dependents to the right of their dependencies", () => {
    const p = layout([
      { id: "a", key: "a", deps: [], state: "READY" },
      { id: "b", key: "b", deps: ["a"], state: "BLOCKED" },
      { id: "c", key: "c", deps: ["a", "b"], state: "BLOCKED" },
      { id: "d", key: "d", deps: [], state: "READY" },
    ]);
    const col = Object.fromEntries(p.map((n) => [n.id, n.col]));
    expect(col).toEqual({ a: 0, b: 1, c: 2, d: 0 });
    expect(p.find((n) => n.id === "d")!.row).toBe(1);
  });
  it("survives a cycle without hanging", () => {
    expect(layout([{ id: "a", key: "a", deps: ["b"], state: "x" }, { id: "b", key: "b", deps: ["a"], state: "x" }])).toHaveLength(2);
  });
});

describe("api", () => {
  it("sends a bearer token", () => {
    expect(authHeaders("abc").Authorization).toBe("Bearer abc");
  });
});
