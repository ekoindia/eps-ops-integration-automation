import { Check, Minus } from "lucide-react";
import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { useConfig, useMeta, useRequests, type RequestFilters } from "@/api/queries";
import type { RequestSummary } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { HelpTip } from "@/components/HelpTip";
import { Kicker } from "@/components/Kicker";
import { ProgressBar } from "@/components/ProgressBar";
import { StatusChip } from "@/components/StatusChip";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";
import { Timestamp } from "@/components/Timestamp";
import { atAttemptCap, progressRatio, viewForStage } from "@/domain/stages";
import { istDayBounds } from "@/domain/time";
import { useStageIndex } from "@/domain/useStageIndex";

import styles from "./RequestsScreen.module.css";

const ICON = { size: 14, strokeWidth: 1.6, "aria-hidden": true } as const;
const PAGE_SIZE = 50;

/**
 * Screen B.
 *
 * Filter state lives in the URL so a filtered view can be pasted to a colleague —
 * there is no other way to share one, since the API has no saved views.
 */
export function RequestsScreen() {
  const [params, setParams] = useSearchParams();
  const meta = useMeta();
  const config = useConfig();
  const stageIndex = useStageIndex();

  const selectedStages = params.getAll("stage");
  const q = params.get("q") ?? "";
  const accountPath = params.get("account_path") ?? "";
  const hasError = params.get("has_error") ?? "";
  const createdAfter = params.get("created_after") ?? "";
  const createdBefore = params.get("created_before") ?? "";
  const sort = params.get("sort") ?? "created_at";
  const order = (params.get("order") as "asc" | "desc") ?? "desc";
  const page = Number(params.get("page") ?? "1");

  const filtered =
    selectedStages.length > 0 ||
    q !== "" ||
    accountPath !== "" ||
    hasError !== "" ||
    createdAfter !== "" ||
    createdBefore !== "";

  const filters: RequestFilters = useMemo(
    () => ({
      stage: selectedStages.length ? selectedStages : undefined,
      q: q || undefined,
      account_path: accountPath || undefined,
      has_error: hasError === "" ? undefined : hasError === "true",
      // The inputs hold an IST day; the API wants explicit, inclusive bounds.
      created_after: createdAfter ? (istDayBounds(createdAfter)?.start ?? createdAfter) : undefined,
      created_before: createdBefore
        ? (istDayBounds(createdBefore)?.end ?? createdBefore)
        : undefined,
      sort,
      order,
      page,
      // Never request more than the server maximum: it returns 422 rather than
      // silently trimming, and a silently-capped page looks exactly like a full one.
      page_size: PAGE_SIZE,
    }),
    [selectedStages.join(","), q, accountPath, hasError, createdAfter, createdBefore, sort, order, page],
  );

  const requests = useRequests(filters);

  const update = (key: string, value: string | null) => {
    const next = new URLSearchParams(params);
    if (value === null || value === "") next.delete(key);
    else next.set(key, value);
    if (key !== "page") next.delete("page");
    setParams(next, { replace: true });
  };

  const toggleStage = (stage: string) => {
    const next = new URLSearchParams(params);
    const current = next.getAll("stage");
    next.delete("stage");
    const updated = current.includes(stage)
      ? current.filter((item) => item !== stage)
      : [...current, stage];
    for (const item of updated) next.append("stage", item);
    next.delete("page");
    setParams(next, { replace: true });
  };

  const clearFilters = () => setParams(new URLSearchParams(), { replace: true });

  const data = requests.data;
  const maxAttempts = config.data?.max_attempts ?? 3;

  return (
    <div className={styles.screen}>
      <Card kicker="Filters" title="Narrow the list">
        <div className={styles.filters}>
          <label className={styles.field}>
            {/* "Find by code", never "Search" — it matches a substring of the CSP code
                and nothing else. A box promising more will disappoint. */}
            <Kicker>Find by code</Kicker>
            <input
              className={`${styles.input} ${styles.inputMono}`}
              type="search"
              value={q}
              placeholder="41930001"
              onChange={(event) => update("q", event.target.value)}
            />
          </label>

          <label className={styles.field}>
            <span className={styles.labelRow}>
              <Kicker>Account path</Kicker>
              <HelpTip label="What is an account path?">
                Whether we created a brand-new account for this partner or found and
                reused one that already existed. Reused is the common case, not a
                fallback.
              </HelpTip>
            </span>
            <select
              className={styles.select}
              value={accountPath}
              onChange={(event) => update("account_path", event.target.value)}
            >
              <option value="">Any</option>
              <option value="created">Created</option>
              <option value="reused">Reused</option>
            </select>
          </label>

          <label className={styles.field}>
            <Kicker>Carries an error</Kicker>
            <select
              className={styles.select}
              value={hasError}
              onChange={(event) => update("has_error", event.target.value)}
            >
              <option value="">Any</option>
              <option value="true">Yes</option>
              <option value="false">No</option>
            </select>
          </label>

          <label className={styles.field}>
            <Kicker>Created after</Kicker>
            <input
              className={styles.input}
              type="date"
              value={createdAfter}
              onChange={(event) => update("created_after", event.target.value)}
            />
          </label>

          <label className={styles.field}>
            <Kicker>Created before</Kicker>
            <input
              className={styles.input}
              type="date"
              value={createdBefore}
              onChange={(event) => update("created_before", event.target.value)}
            />
          </label>

          <label className={styles.field}>
            <Kicker>Sort</Kicker>
            <select
              className={styles.select}
              value={`${sort}:${order}`}
              onChange={(event) => {
                const [nextSort, nextOrder] = event.target.value.split(":");
                const next = new URLSearchParams(params);
                next.set("sort", nextSort ?? "created_at");
                next.set("order", nextOrder ?? "desc");
                next.delete("page");
                setParams(next, { replace: true });
              }}
            >
              <option value="created_at:desc">Newest first</option>
              <option value="created_at:asc">Oldest first</option>
              <option value="updated_at:desc">Recently updated</option>
              {/* completed_at is null for everything except COMPLETED, so sorting by
                  it puts every unfinished request in one undifferentiated block. */}
              <option value="completed_at:desc">Completed, newest first</option>
              <option value="csp_code:asc">Code, ascending</option>
              <option value="attempts:desc">Most attempts</option>
              <option value="stage:asc">Stage</option>
            </select>
          </label>

          {filtered ? (
            <Button variant="quiet" onClick={clearFilters}>
              Clear filters
            </Button>
          ) : null}
        </div>

        <div>
          <span className={styles.labelRow}>
            <Kicker>Stage</Kicker>
            <HelpTip label="What is a stage?">
              Where a partner currently sits in the sign-up process. Tap one or more
              to show only partners at that point — tap again to remove it.
            </HelpTip>
          </span>
          <div className={styles.stageOptions}>
            {(meta.data?.stages ?? []).map((info) => (
              <button
                key={info.stage}
                type="button"
                className={`${styles.stageToggle} ${
                  selectedStages.includes(info.stage) ? styles.stageToggleOn : ""
                }`}
                onClick={() => toggleStage(info.stage)}
                aria-pressed={selectedStages.includes(info.stage)}
              >
                <StatusChip stage={info.stage} />
              </button>
            ))}
          </div>
        </div>
      </Card>

      {requests.isLoading && !data ? <LoadingState label="Loading requests" /> : null}
      {requests.isError && !data ? <ErrorState error={requests.error} /> : null}

      {data && data.items.length === 0 ? (
        filtered ? (
          <EmptyState
            headline="No requests match this filter"
            detail="The pipeline has rows; none of them look like this."
            actions={
              <Button variant="secondary" onClick={clearFilters}>
                Clear filters
              </Button>
            }
          />
        ) : (
          <EmptyState
            headline="No requests at all"
            detail="Nothing has been through the pipeline on this box yet."
          />
        )
      ) : null}

      {data && data.items.length > 0 ? (
        <Card kicker="Requests" title={`${data.total} matching`}>
          <div className={styles.tableWrap}>
            <table className={`${styles.table} stacks`}>
              <thead>
                <tr>
                  <th scope="col">Code</th>
                  <th scope="col">
                    <span className={styles.labelRow}>
                      Stage
                      <HelpTip label="What is a stage?">
                        Where this partner currently sits in the sign-up process.
                      </HelpTip>
                    </span>
                  </th>
                  <th scope="col">Progress</th>
                  <th scope="col">Created</th>
                  <th scope="col">Completed</th>
                  <th scope="col">Credentials</th>
                  <th scope="col">
                    <span className={styles.labelRow}>
                      Attempts
                      <HelpTip label="What is an attempt?">
                        How many times this partner has failed and been retried. Empty
                        means it has never failed — that is the normal case.
                      </HelpTip>
                    </span>
                  </th>
                  <th scope="col">Last error</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((row) => (
                  <RequestRow
                    key={row.csp_code}
                    row={row}
                    maxAttempts={maxAttempts}
                    stageIndex={stageIndex}
                  />
                ))}
              </tbody>
            </table>
          </div>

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
              page {data.page} of {data.pages} · {data.total} row{data.total === 1 ? "" : "s"}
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

function RequestRow({
  row,
  maxAttempts,
  stageIndex,
}: {
  row: RequestSummary;
  maxAttempts: number;
  stageIndex: ReturnType<typeof useStageIndex>;
}) {
  const view = viewForStage(row.stage, stageIndex);
  const ratio = progressRatio(view.rank);

  return (
    <tr>
      <td data-label="Code">
        <Link to={`/requests/${row.csp_code}`} className={styles.code}>
          {row.csp_code}
        </Link>
      </td>
      <td data-label="Stage">
        <StatusChip stage={row.stage} />
      </td>
      <td data-label="Progress">
        {/* rank === -1 means off the happy path: the chip alone, no bar. */}
        {ratio === null ? (
          <span className={styles.muted}>—</span>
        ) : (
          <ProgressBar
            ratio={ratio}
            family={view.family}
            text={`${view.rank}/8`}
            ariaLabel={`Step ${view.rank} of 8`}
          />
        )}
      </td>
      <td data-label="Created">
        <Timestamp value={row.created_at} mode="short" />
      </td>
      <td data-label="Completed">
        <Timestamp value={row.completed_at} mode="short" muted />
      </td>
      <td data-label="Credentials">
        {/* Driven by `credentials_sent`, never by `has_credentials_draft`. A draft
            existing means we built it; only the _sent flag is proof it went out. */}
        {row.credentials_sent ? (
          <span className={`${styles.tick} ${styles.tickSent}`}>
            <Check {...ICON} /> sent
          </span>
        ) : (
          <span className={`${styles.tick} ${styles.tickNot}`}>
            <Minus {...ICON} /> not sent
          </span>
        )}
      </td>
      <td data-label="Attempts">
        {/* Shown only when non-zero: 0 attempts is what a healthy row looks like. */}
        {row.attempts > 0 ? (
          <span className={styles.numeric}>
            {row.attempts} / {maxAttempts}
            {atAttemptCap(row.attempts, maxAttempts) ? " · at the cap" : ""}
          </span>
        ) : (
          <span className={styles.muted}>—</span>
        )}
      </td>
      <td data-label="Last error">
        {row.last_error ? (
          <span className={styles.errorCell} title={row.last_error}>
            {row.last_error}
          </span>
        ) : (
          <span className={styles.muted}>—</span>
        )}
      </td>
    </tr>
  );
}
