import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

describe("Modal focus-stability regression", () => {
  it("keeps useEffect keyed only on [open] via onCloseRef so typing never steals focus", () => {
    const source = fs.readFileSync(
      path.join(__dirname, "Modal.tsx"),
      "utf-8"
    );
    expect(source).toContain("onCloseRef");
    expect(source).toContain("onCloseRef.current = onClose");
    expect(source).toMatch(/\[open\]/);
    expect(source).not.toMatch(/\[open,\s*onClose\]/);
  });
});
