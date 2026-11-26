import { Menu, Moon, Search, Sun } from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";

import { useHealth, useReply3Health, useReply3Stats, useStats } from "@/api/queries";
import { API_BASE_URL, REPLY3_API_BASE_URL } from "@/api/client";
import { Button } from "@/components/Button";

import styles from "./AppShell.module.css";
import { reachability, STATE_LABEL, type Reachability } from "./reachability";
import {
  RAIL_GROUPS,
  ROUTES,
  routeForPath,
  type RouteDefinition,
  type RouteService,
} from "./navigation";
import { useTheme } from "./theme";

/** The kit's icon geometry: 24px grid, 1.6px stroke, currentColor. */
const ICON_PROPS = { size: 20, strokeWidth: 1.6, "aria-hidden": true } as const;

function BrandMark() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="24"
      height="24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="square"
      aria-hidden="true"
    >
      <path d="M4 6h16M4 12h11M4 18h16" />
    </svg>
  );
}

export function AppShell() {
  const location = useLocation();
  const navigate = useNavigate();
  const { theme, toggle } = useTheme();

  // Only the narrow, off-canvas state needs React. The labelled and collapsed states
  // are pure CSS, so a laptop never re-renders the shell on a resize.
  const [navOpen, setNavOpen] = useState(false);
  useEffect(() => setNavOpen(false), [location.pathname]);
  useEffect(() => {
    if (!navOpen) return undefined;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setNavOpen(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [navOpen]);

  const health = useHealth();
  const reply3 = useReply3Health();

  const available: Record<RouteService, boolean> = {
    // Neither backend: the operations board explains whichever service is missing, and
    // About and Settings are how you fix an outage. They are never withdrawn.
    shell: true,
    // Provisioning is the shell's own probe: its screens stay reachable even while it is
    // down, because the error they render is the most useful thing on the page.
    provision: true,
    // reply3 is its own service and its own deployment. Absent means the icons go, not
    // that the dashboard is broken.
    reply3: !(reply3.isError && !reply3.data),
  };

  // The two counts that mean a person is needed, one per service.
  //
  // reply3's comes from `/stats`, not from its `/health`. `/health.send_backlog`
  // sees only stuck SENDS -- on the live store that is 0 while 22 threads sit
  // refused or withheld with nobody told, so a badge driven by it is dark
  // exactly when it matters. `needs_a_human_threads` is the de-duplicated union
  // of both queues, computed server-side because the two overlap.
  const reply3Stats = useReply3Stats(available.reply3);
  // Provisioning's likewise comes from `/stats.needs_attention` (parked +
  // quarantined + unresolved), the number the board's tile and the /attention
  // queue show. `/health` has no quarantined count, so a badge built from it
  // stayed dark over a queue holding a QUARANTINED request.
  const stats = useStats();
  const credentialsWaiting = stats.data
    ? stats.data.needs_attention > 0
    : (health.data?.parked_count ?? 0) > 0 || (health.data?.unparsed_count ?? 0) > 0;
  const repliesWaiting = (reply3Stats.data?.needs_a_human_threads ?? 0) > 0;
  const badged: Record<string, boolean> = {
    // One rail item for both queues since 2026-10-11; lit when either has someone.
    "/queue": credentialsWaiting || repliesWaiting,
    "/replies/logs": (reply3Stats.data?.log_checks_open ?? 0) > 0,
  };

  const route = routeForPath(location.pathname);
  const visibleRoutes = ROUTES.filter((item) => available[item.service]);

  // The third consumer of the ROUTES table, which is the point of keeping titles there
  // rather than in each screen: the rail, the header and the tab cannot drift apart.
  useEffect(() => {
    document.title = route ? `${route.kicker} · Eko provisioning` : "Eko provisioning";
  }, [route]);

  const backends: { label: string; state: Reachability; url: string; version?: string }[] = [
    {
      label: "Live credentials shared",
      state: reachability(health.isError, health.isLoading, health.data?.status),
      url: API_BASE_URL,
      version: health.data?.version,
    },
    {
      label: "Diagnosis",
      state: reachability(reply3.isError, reply3.isLoading, reply3.data?.status),
      url: REPLY3_API_BASE_URL,
      version: reply3.data?.version,
    },
  ];

  return (
    // The skip link is the first child and must stay there: with labels and a search
    // field the rail is more tab stops before the content, not fewer. Nothing in its
    // ancestor chain may take `overflow: hidden`, which is why the sheet rounds its
    // corners piece by piece rather than clipping them.
    <div className={styles.shell}>
      <a className={styles.skip} href="#main-content">
        Skip to content
      </a>

      <div className={styles.sheet}>
        {/* Only present below 720px, where the rail is off-canvas. */}
        <div
          className={navOpen ? `${styles.scrim} ${styles.scrimOpen}` : styles.scrim}
          onClick={() => setNavOpen(false)}
          aria-hidden="true"
        />

        <nav
          id="app-nav"
          className={navOpen ? `${styles.rail} ${styles.railOpen}` : styles.rail}
          aria-label="Sections"
        >
          <div className={styles.brand}>
            <span aria-hidden="true">
              <BrandMark />
            </span>
            <span className={styles.wordmark} aria-hidden="true">
              Eko
            </span>
          </div>

          {/* The bands scroll; the reference band does not. Eleven labelled rows plus a
              pinned band is taller than a 700px laptop viewport, and a pinned band that
              scrolls away is not pinned. */}
          <div className={styles.railBands}>
            {/* One band per group, in RAIL_GROUPS order, with reference pushed to the
                bottom. A band whose every route is withdrawn renders nothing at all —
                an orphan separator would imply a section that is merely empty.

                The bands carry no visible heading, unlike the reference's MENU /
                GENERAL. Ours are named after their backend and two of them contain an
                item of the same name, so a heading would print "Provisioning" directly
                above "Provisioning". The hairline and the accessible group name say it
                without the repetition. */}
            {RAIL_GROUPS.map(({ group, label }) => {
              const items = visibleRoutes.filter((item) => item.group === group);
              if (items.length === 0) return null;
              return (
                <div
                  key={group}
                  className={group === "reference" ? styles.railFoot : styles.railNav}
                  role="group"
                  aria-label={label}
                >
                  {items.map((item) => (
                    <RailItem key={item.path} item={item} badge={badged[item.path] ?? false} />
                  ))}
                </div>
              );
            })}
          </div>
        </nav>

        <div className={styles.main}>
          <header className={styles.header} role="banner">
            {/* The wrapper, not the Button, carries the visibility: .button and a
                .navToggle on the same element are both one class deep, so which one
                won would come down to stylesheet order. */}
            <div className={styles.navToggle}>
              <Button
                variant="quiet"
                onClick={() => setNavOpen((open) => !open)}
                icon={<Menu {...ICON_PROPS} />}
                aria-expanded={navOpen}
                aria-controls="app-nav"
                aria-label="Sections"
              />
            </div>

            <div className={styles.headerTitle}>
              <h1 className={styles.pageName}>{route?.kicker ?? "Not found"}</h1>
              {route ? <p className={styles.pageNote}>{route.title}</p> : null}
            </div>

            {/* "Find by code", never "Search": it matches a substring of a CSP code and
                nothing else. There is no cross-service search to offer — reply3 is keyed
                by thread id and shares no key with provisioning — and a box that quietly
                searched one backend would be lying about its reach. */}
            <form
              className={styles.find}
              role="search"
              onSubmit={(event) => {
                event.preventDefault();
                const code = new FormData(event.currentTarget).get("code");
                const trimmed = typeof code === "string" ? code.trim() : "";
                if (trimmed) navigate(`/requests?q=${encodeURIComponent(trimmed)}`);
              }}
            >
              <Search size={15} strokeWidth={1.6} aria-hidden="true" />
              <input
                className={styles.findInput}
                type="search"
                name="code"
                placeholder="41930001"
                // Not "Find by code": the Requests screen's own filter carries that
                // label, and two controls with one name on one page is a coin toss.
                aria-label="Find a request by code"
              />
            </form>

            <div className={styles.headerFacts}>
              {/* One dot per backend, because there are two and they fail independently.
                  A single "Backend: ok" was true when there was one service; with two it
                  would report the health of whichever happened to be checked and hide the
                  outage in the other. They stay in the header rather than moving to the
                  rail's foot: an outage has to be visible above the fold, and this is
                  the slot the reference spends on an avatar and an email address. */}
              {backends.map((backend) => (
                <span
                  key={backend.label}
                  className={styles.fact}
                  title={
                    backend.version
                      ? `${backend.label} at ${backend.url} · version ${backend.version}`
                      : `${backend.label} at ${backend.url}`
                  }
                >
                  <span className={`${styles.dot} ${DOT_CLASS[backend.state]}`} />
                  <span>{backend.label}</span>
                  <span className={styles.factValue}>{STATE_LABEL[backend.state]}</span>
                </span>
              ))}

              <Button
                variant="quiet"
                onClick={toggle}
                icon={theme === "dark" ? <Sun {...ICON_PROPS} /> : <Moon {...ICON_PROPS} />}
                aria-label={
                  theme === "dark" ? "Switch to the light theme" : "Switch to the dark theme"
                }
              >
                {theme === "dark" ? "Light" : "Dark"}
              </Button>
            </div>
          </header>

          <main className={styles.content} id="main-content">
            <Outlet />
          </main>
        </div>
      </div>
    </div>
  );
}

const DOT_CLASS: Record<Reachability, string> = {
  up: styles.dotGood,
  degraded: styles.dotWarn,
  down: styles.dotBad,
  checking: styles.dotNeutral,
};

function RailItem({ item, badge }: { item: RouteDefinition; badge: boolean }) {
  const Icon = item.icon;
  return (
    // The aria-label stays even though the label is now visible text, and it stays
    // character-identical. It is what carries the badge's meaning into the
    // accessibility tree — a red dot that says nothing is the failure this suffix
    // exists to prevent — and aria-label wins over content, so the collapsed rail
    // and the labelled rail have exactly the same accessible names.
    <NavLink
      to={item.path}
      // Exact match when another rail item lives under this one: `/replies`
      // stayed lit on `/replies/log` and `/replies/topics`, so two items read
      // as the current page. `/requests` keeps prefix matching for its detail.
      end={ROUTES.some(
        (other) =>
          other.path !== item.path &&
          other.path.startsWith(item.path === "/" ? "/" : `${item.path}/`),
      )}
      className={({ isActive }) =>
        isActive ? `${styles.railItem} ${styles.railItemActive}` : styles.railItem
      }
      title={item.kicker}
      aria-label={badge ? `${item.kicker} — work is waiting` : item.kicker}
    >
      <Icon size={22} strokeWidth={1.6} aria-hidden="true" />
      <span className={styles.railLabel} aria-hidden="true">
        {item.kicker}
      </span>
      {badge ? <span className={styles.railBadge} aria-hidden="true" /> : null}
    </NavLink>
  );
}
