import { Link, useSearchParams } from "react-router-dom";

import { useActivity } from "@/api/queries";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { Kicker } from "@/components/Kicker";
import { StatusChip } from "@/components/StatusChip";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";

import styles from "./ActivityScreen.module.css";

const PAGE_SIZE = 50;

/**
 * Screen D2 — the board shows ten rows; this is the rest.
 *
 * A clean run writes about nine rows, so this is the busiest list in the app and
 * still small. Notes are rendered as plain text: the vocabulary is open, includes
 * strings from pipeline versions that no longer exist, and must never be parsed.
 */
export function ActivityScreen() {
  const [params, setParams] = useSearchParams();
  const cspCode = params.get("csp_code") ?? "";
  const page = Number(params.get("page") ?? "1");

  const activity = useActivity({
    csp_code: cspCode || undefined,
    page,
    page_size: PAGE_SIZE,
  });

  const update = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    if (key !== "page") next.delete("page");
    setParams(next, { replace: true });
  };

  const data = activity.data;

  return (
    <div className={styles.screen}>
      <Card kicker="Filter" title="One partner, or all of them">
        <div className={styles.filters}>
          <label className={styles.field}>
            <Kicker>CSP code</Kicker>
            <input
              className={styles.input}
              type="search"
              value={cspCode}
              placeholder="41930001"
              onChange={(event) => update("csp_code", event.target.value)}
            />
          </label>
          {cspCode ? (
            <Button variant="quiet" onClick={() => update("csp_code", "")}>
              Clear filter
            </Button>
          ) : null}
        </div>
      </Card>

      {activity.isLoading && !data ? <LoadingState label="Loading the feed" /> : null}
      {activity.isError && !data ? <ErrorState error={activity.error} /> : null}

      {data && data.items.length === 0 ? (
        cspCode ? (
          <EmptyState
            headline={`No activity for ${cspCode}`}
            detail="Either that partner has never been through the pipeline, or the code is mistyped."
            actions={
              <Button variant="secondary" onClick={() => update("csp_code", "")}>
                Clear filter
              </Button>
            }
          />
        ) : (
          <EmptyState
            headline="Nothing has happened yet"
            detail="No stage change has been recorded on this box."
          />
        )
      ) : null}

      {data && data.items.length > 0 ? (
        <Card kicker="Activity" title={`${data.total} stage change${data.total === 1 ? "" : "s"}`}>
          <ul className={styles.feed}>
            {data.items.map((entry, index) => (
              <li className={styles.row} key={`${entry.csp_code}-${entry.at}-${index}`}>
                <Link to={`/requests/${entry.csp_code}`} className={styles.code}>
                  {entry.csp_code}
                </Link>
                {entry.from_stage ? (
                  <>
                    <StatusChip stage={entry.from_stage} />
                    <span className={styles.arrow} aria-label="to">
                      &rarr;
                    </span>
                  </>
                ) : null}
                <StatusChip stage={entry.to_stage} />
                {entry.note ? <span className={styles.note}>{entry.note}</span> : null}
                <span className={styles.time}>
                  <Timestamp value={entry.at} mode="relative" muted />
                </span>
              </li>
            ))}
          </ul>

          <div className={styles.pager}>
            <Button
              variant="secondary"
              size="small"
              disabled={data.page <= 1}
              onClick={() => update("page", String(data.page - 1))}
            >
              Previous
            </Button>
            <span className={styles.pagerText}>
              page {data.page} of {data.pages}
            </span>
            <Button
              variant="secondary"
              size="small"
              disabled={!data.has_next}
              onClick={() => update("page", String(data.page + 1))}
            >
              Next
            </Button>
          </div>
        </Card>
      ) : null}
    </div>
  );
}
