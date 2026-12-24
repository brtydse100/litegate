import { describe, expect, it } from "vitest";
import { limitOrigin, plural, reached, shortMoney } from "./orgModel";

describe("limitOrigin", () => {
  it("shows a limit configured on the group itself", () => {
    expect(limitOrigin({ id: "apps", budget_source: "apps" })).toEqual({
      tag: "set here",
      description:
        "From configuration. Only for people without their own amount or a share of a team budget",
    });
  });

  it("says that a limit on a group with sub-groups limits nobody", () => {
    expect(
      limitOrigin({ id: "eng", budget_source: "eng" }, true).description,
    ).toMatch(/limits nobody here/);
  });

  it("never claims a limit the group does not configure", () => {
    expect(limitOrigin({ id: "apps", budget_source: null })).toEqual({
      tag: "",
      description: "Not set in configuration for this group",
    });
  });
});

describe("reached", () => {
  it("compares unrounded spend with the threshold", () => {
    expect(reached(79.6, 100, 80)).toBe(false);
    expect(reached(80, 100, 80)).toBe(true);
    expect(reached(5, null, 80)).toBe(false);
    expect(reached(null, 100, 80)).toBe(false);
  });
});

describe("shortMoney", () => {
  it("puts the sign before the currency symbol", () => {
    expect(shortMoney(-5)).toBe("-$5");
    expect(shortMoney(1200)).toBe("$1,200");
    expect(shortMoney(null)).toBe("—");
  });
});

describe("plural", () => {
  it("pluralises level names", () => {
    expect(plural(2, "Branch")).toBe("2 branches");
    expect(plural(1, "Branch")).toBe("1 branch");
    expect(plural(3, "Team")).toBe("3 teams");
    expect(plural(2, "Person")).toBe("2 people");
  });
});
