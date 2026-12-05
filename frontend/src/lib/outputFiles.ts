import type { OutputFile } from "../types";

export function areOutputFilesEqual(
  previous: OutputFile[],
  next: OutputFile[]
): boolean {
  if (previous.length !== next.length) {
    return false;
  }

  return previous.every((file, index) => {
    const candidate = next[index];
    return (
      file.path === candidate.path &&
      file.size === candidate.size &&
      file.mtime === candidate.mtime
    );
  });
}
