import { useSearchParams } from "react-router-dom";

import { useReply3Stats, useStats } from "@/api/queries";
import { AttentionScreen } from "@/screens/AttentionScreen";
import { WaitingScreen } from "@/screens/WaitingScreen";

import styles from "./QueueScreen.module.css";

type Tab = "credentials" | "replies";

const TABS: { key: Tab; label: string }[] = [
  { key: "credentials", label: "Live credentials" },
  { key: "replies", label: "Partner replies" },
];

/**
 * Everything waiting on a person, on one page (owner, 2026-10-11).
 *
 * It was two rail items in two bands -- "Needs a person" (provisioning) and
 * "Waiting on a person" (reply3). Now one page with **one tab per service**, and
 * each tab is that service's own screen, unchanged. The counts are shown side by
 * side and never added: a parked CSP code and a withheld partner reply are
 * answered by different people. The old addresses redirect to the matching tab.
 */
export function QueueScreen() {
  const [params, setParams] = useSearchParams();
  const credentials = useStats().data?.needs_attention;
  const replies = useReply3Stats().data?.needs_a_human_threads;

  const asked = params.get("tab");
  const tab: Tab =
    asked === "credentials" || asked === "replies"
      ? asked
      : (credentials ?? 0) === 0 && (replies ?? 0) > 0
        ? "replies"
        : "credentials";
  const counts: Record<Tab, number | undefined> = { credentials, replies };

  return (
    <div className={styles.screen}>
      <div className={styles.tabs} role="tablist" aria-label="Queue">
        {TABS.map((item) => (
          <button
            key={item.key}
            type="button"
            role="tab"
            id={`queue-tab-${item.key}`}
            aria-selected={tab === item.key}
            aria-controls={`queue-panel-${item.key}`}
            className={styles.tab}
            onClick={() => setParams({ tab: item.key }, { replace: true })}
          >
            <span>{item.label}</span>
            {counts[item.key] !== undefined ? (
              <span
                className={(counts[item.key] ?? 0) > 0 ? `${styles.count} ${styles.countBusy}` : styles.count}
              >
                {counts[item.key]}
              </span>
            ) : null}
          </button>
        ))}
      </div>
      <div
        role="tabpanel"
        id={`queue-panel-${tab}`}
        aria-labelledby={`queue-tab-${tab}`}
        className={styles.panel}
      >
        {tab === "credentials" ? <AttentionScreen /> : <WaitingScreen />}
      </div>
    </div>
  );
}
