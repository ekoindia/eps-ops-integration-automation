import { useMemo, useState } from "react";

import { REPLY3_API_BASE_URL } from "@/api/client";
import { useReply3Endpoints, useReply3Health, useReply3Meta } from "@/api/queries";
import type { EndpointOut } from "@/api/types";
import { Button } from "@/components/Button";
import { Card } from "@/components/Card";
import { Figure } from "@/components/Figure";
import { HelpTip } from "@/components/HelpTip";
import { Kicker } from "@/components/Kicker";
import { EmptyState, ErrorState, LoadingState } from "@/components/States";

import styles from "./EndpointsScreen.module.css";

const PAGE_SIZE = 25;

/** The API's own ceiling. One request gets the whole snapshot while it fits under this. */
const FACET_PAGE_SIZE = 200;

/**
 * Screen I — the documented endpoints, as the diagnosis engine sees them.
 *
 * This answers "what does this system think it knows?" without an SSH session. It is the
 * pinned MCP bundle — the same registry every diagnosis rule reads, so a reply citing an
 * endpoint and this listing cannot disagree.
 *
 * Until 2026-09-21 it was that snapshot *plus* a layer read out of the partner Integration
 * Guide, and most of this screen's chrome existed to keep the two apart: a `GUIDE` chip, a
 * "primary input only" note, a banner counting the partial rows. The Guide was deleted when
 * the bundle became the only source of truth, so every row now enumerates its parameters and
 * all of that machinery reported the same thing about every endpoint. It is gone with it.
 */
export function EndpointsScreen() {
  const health = useReply3Health();
  const meta = useReply3Meta();

  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [page, setPage] = useState(1);

  const endpoints = useReply3Endpoints({
    q: query.trim() || undefined,
    category: category || undefined,
    page,
    page_size: PAGE_SIZE,
  });

  // A single unfiltered read, only to build an honest category list with counts. The
  // server filters `category` by exact match and cannot filter for "no category at all",
  // so an uncategorised entry is counted here and reached through search.
  const facets = useReply3Endpoints({ page: 1, page_size: FACET_PAGE_SIZE });

  const categories = useMemo(() => {
    const counts = new Map<string, number>();
    for (const item of facets.data?.items ?? []) {
      if (!item.category) continue;
      counts.set(item.category, (counts.get(item.category) ?? 0) + 1);
    }
    return [...counts.entries()].sort(([left], [right]) => left.localeCompare(right));
  }, [facets.data?.items]);

  if (health.isError && !health.data) {
    return (
      <EmptyState
        headline="The diagnosis service is not answering"
        detail={
          <>
            This listing comes from <code>{REPLY3_API_BASE_URL}</code>, which did not
            respond. The rest of the dashboard reads different services and is unaffected.
          </>
        }
      />
    );
  }

  return (
    <div className={styles.screen}>
      <Card
        kicker="Snapshot"
        title="The documentation it diagnoses against"
        footer={
          <span>
            Pinned, not fetched live. The engine diagnoses against this snapshot, so a
            partner reply and this page cannot disagree — regenerating it is a deliberate
            act on the box.
          </span>
        }
      >
        <div className={styles.facts}>
          <Figure
            label="Endpoints"
            value={meta.data?.endpoint_count ?? endpoints.data?.total ?? "—"}
          />
          <Figure label="Docs version" value={meta.data?.docs_version ?? "—"} />
        </div>

        {meta.data?.docs_version === "unavailable" ? (
          <p className={styles.hint}>
            No documentation snapshot is loaded on this box. Every diagnosis rule reads
            that registry, so a run here would have nothing to check a request against.
          </p>
        ) : null}
      </Card>

      <Card
        kicker="Reference"
        title={
          <span className={styles.titleRow}>
            Search the documented endpoints
            <HelpTip label="Where does this come from?">
              One source: the pinned <code>@ekoindia/eps-context-mcp</code> bundle, which
              enumerates every parameter of every endpoint it carries. A second layer read
              out of the partner Integration Guide was removed on 2026-09-21.
            </HelpTip>
          </span>
        }
      >
        <div className={styles.filters}>
          <label className={styles.field}>
            <Kicker>Search</Kicker>
            <input
              className={`${styles.input} ${styles.search}`}
              type="search"
              value={query}
              placeholder="pennydrop, /tools/kyc, aeps"
              onChange={(event) => {
                setQuery(event.target.value);
                setPage(1);
              }}
            />
          </label>

          <label className={styles.field}>
            <Kicker>Category</Kicker>
            <select
              className={styles.select}
              value={category}
              onChange={(event) => {
                setCategory(event.target.value);
                setPage(1);
              }}
            >
              <option value="">Every category</option>
              {categories.map(([name, count]) => (
                <option value={name} key={name}>
                  {name} ({count})
                </option>
              ))}
            </select>
          </label>

          {query || category ? (
            <Button
              variant="quiet"
              size="small"
              onClick={() => {
                setQuery("");
                setCategory("");
                setPage(1);
              }}
            >
              Clear
            </Button>
          ) : null}
        </div>

        <p className={styles.hint}>
          Matches a substring of the slug, the name or the path. An endpoint with no
          category is reached by search rather than by the dropdown.
        </p>

        {endpoints.isLoading && !endpoints.data ? (
          <LoadingState label="Loading the endpoint snapshot" />
        ) : null}
        {endpoints.isError ? <ErrorState error={endpoints.error} /> : null}

        {endpoints.data && endpoints.data.items.length === 0 ? (
          <EmptyState
            headline={query ? `Nothing matches “${query.trim()}”` : "No endpoint in this category"}
            detail="Only what the pinned MCP bundle contains is here. An endpoint the engine has never been told about will not appear."
          />
        ) : null}

        {endpoints.data && endpoints.data.items.length > 0 ? (
          <>
            <div className="scroll-x">
              <table className={`${styles.table} stacks`}>
                <thead>
                  <tr>
                    <th scope="col">Endpoint</th>
                    <th scope="col">Name</th>
                    <th scope="col">Required</th>
                    <th scope="col">Source</th>
                  </tr>
                </thead>
                <tbody>
                  {endpoints.data.items.map((item) => (
                    <EndpointRow key={item.slug} item={item} />
                  ))}
                </tbody>
              </table>
            </div>

            <div className={styles.pager}>
              <Button
                variant="quiet"
                size="small"
                onClick={() => setPage(Math.max(1, page - 1))}
                disabled={page <= 1}
              >
                Previous
              </Button>
              <span className={styles.pagerText}>
                page {endpoints.data.page} of {endpoints.data.pages} ·{" "}
                {endpoints.data.total.toLocaleString()} endpoint
                {endpoints.data.total === 1 ? "" : "s"}
              </span>
              <Button
                variant="quiet"
                size="small"
                onClick={() => setPage(page + 1)}
                disabled={!endpoints.data.has_next}
              >
                Next
              </Button>
            </div>
          </>
        ) : null}
      </Card>
    </div>
  );
}

function EndpointRow({ item }: { item: EndpointOut }) {
  const required = [
    ...item.required_headers.map((name) => `${name} (header)`),
    ...item.required_params,
  ];

  return (
    <tr>
      <td data-label="Endpoint">
        <span className={styles.route}>
          <span className={styles.method}>{item.method}</span>
          <span className={styles.path}>{item.path}</span>
        </span>
      </td>
      <td data-label="Name">
        <p className={styles.name}>{item.name || item.slug}</p>
        {item.summary ? <p className={styles.summary}>{item.summary}</p> : null}
      </td>
      <td data-label="Required">
        {required.length > 0 ? (
          <ul className={styles.params}>
            {required.map((name) => (
              <li className={styles.param} key={name}>
                {name}
              </li>
            ))}
          </ul>
        ) : (
          <span className={styles.none}>none recorded</span>
        )}

      </td>
      <td data-label="Source">
        {item.docs_url ? (
          <p className={styles.summary}>
            <a href={item.docs_url} target="_blank" rel="noreferrer noopener">
              Documentation
            </a>
          </p>
        ) : null}
      </td>
    </tr>
  );
}
