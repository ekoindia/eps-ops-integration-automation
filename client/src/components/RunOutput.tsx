import { useEffect, useMemo, useState } from "react";

import styles from "./Facts.module.css";

/**
 * Run output and the operator log, rendered verbatim.
 *
 * `output` is the actual diagnostic — a few KB, secrets scrubbed server-side
 * before it is served. **Only the line PREFIX is inspected** (`[ ok]`, `[   ]`,
 * `[ !! ]`), never the message after it: the vocabulary of those messages is open
 * and changes between versions, so anything that parsed the text would go quietly
 * wrong on the next release.
 *
 * `tabIndex={0}` is load-bearing. The block scrolls, and a scrollable region that
 * cannot be focused cannot be scrolled from the keyboard.
 */
export function RunOutput({ output }: { output: string }) {
  const lines = useMemo(() => output.split("\n"), [output]);
  return (
    <pre className={styles.output} aria-label="Run output" tabIndex={0}>
      {lines.map((line, index) => (
        <span key={index} className={classForLine(line)}>
          {line}
          {"\n"}
        </span>
      ))}
    </pre>
  );
}

function classForLine(line: string): string {
  if (line.startsWith("[ ok]")) return styles.lineOk;
  if (line.startsWith("[ !! ]") || line.startsWith("[!!]")) return styles.lineBad;
  if (line.startsWith("[   ]")) return styles.lineQuiet;
  return "";
}

/** A visible elapsed timer, not a spinner that implies seconds. A run takes minutes. */
export function Elapsed({
  startedAt,
  finishedAt,
}: {
  startedAt: string | null | undefined;
  finishedAt: string | null | undefined;
}) {
  const [, setTick] = useState(0);

  useEffect(() => {
    if (finishedAt) return;
    const timer = window.setInterval(() => setTick((value) => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, [finishedAt]);

  if (!startedAt) return <span>—</span>;
  const start = new Date(startedAt).getTime();
  const end = finishedAt ? new Date(finishedAt).getTime() : Date.now();
  const seconds = Math.max(0, Math.floor((end - start) / 1000));
  const minutes = Math.floor(seconds / 60);

  return (
    <span title={finishedAt ? "Finished" : "Running"}>
      {`${minutes}m ${String(seconds % 60).padStart(2, "0")}s`}
      {finishedAt ? null : " elapsed"}
    </span>
  );
}
