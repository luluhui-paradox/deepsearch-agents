import { describe, expect, it } from "vitest";
import type { OutputFile } from "../types";
import { areOutputFilesEqual } from "./outputFiles";

function createFile(overrides: Partial<OutputFile> = {}): OutputFile {
  return {
    name: "report.md",
    type: "file",
    path: "/app/output/session/report.md",
    size: 1024,
    mtime: 1000,
    ...overrides
  };
}

describe("areOutputFilesEqual", () => {
  it("returns true when file metadata and order are unchanged", () => {
    expect(areOutputFilesEqual([createFile()], [createFile()])).toBe(true);
    expect(areOutputFilesEqual([], [])).toBe(true);
  });

  it("detects additions and removals", () => {
    const report = createFile();
    expect(areOutputFilesEqual([], [report])).toBe(false);
    expect(areOutputFilesEqual([report], [])).toBe(false);
  });

  it("detects changes to path, size, and modification time", () => {
    const report = createFile();
    expect(
      areOutputFilesEqual([report], [createFile({ path: "/other/report.md" })])
    ).toBe(false);
    expect(areOutputFilesEqual([report], [createFile({ size: 2048 })])).toBe(false);
    expect(areOutputFilesEqual([report], [createFile({ mtime: 2000 })])).toBe(false);
  });
});
