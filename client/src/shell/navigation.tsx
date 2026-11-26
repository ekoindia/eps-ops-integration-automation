/**
 * The routes, and the rail they draw.
 *
 * Screen titles live here rather than inside each screen so the rail, the header and
 * the document title cannot drift apart.
 *
 * `service` is what decides whether a route is offered at all. The dashboard fronts
 * two independent backends and either can be absent while the other is healthy, so a
 * rail icon is hidden when its service is not answering rather than leading somebody
 * to a screen that can only report a failure. `AppShell` owns that check; this file
 * only declares which service a route belongs to.
 *
 * `group` is what decides where a route sits. The rail is banded by the thing a
 * screen is about — the overview, then one band per pipeline, then reference — so
 * the shape of the rail says which backend a screen reads before anything is
 * clicked. Each pipeline gets a board, a list and a waiting queue, in that order, so
 * the two bands read the same way.
 */
import {
  BookMarked,
  Eye,
  FileSearch,
  Info,
  Layers,
  LayoutDashboard,
  ListChecks,
  MessageSquareReply,
  Settings,
  ShieldAlert,
  Tags,
  UserCheck,
  type LucideIcon,
} from "lucide-react";

/** Which backend a screen reads. `provision` is always offered — it is the shell's own probe. */
export type BackendService = "provision" | "reply3";

/**
 * A route may also belong to NEITHER backend. The operations board reads both and
 * explains whichever is missing; About and Settings read neither and must stay
 * reachable when everything is down, because what they say is how you fix it.
 */
export type RouteService = BackendService | "shell";

export type RailGroup = "overview" | "provisioning" | "replies" | "reference";

/** Rail order, and the accessible name of each band. */
export const RAIL_GROUPS: { group: RailGroup; label: string }[] = [
  { group: "overview", label: "Overview" },
  { group: "provisioning", label: "Provisioning" },
  { group: "replies", label: "Replies" },
  { group: "reference", label: "Reference" },
];

export interface RouteDefinition {
  path: string;
  /** Label/11 kicker above the title. The kit's signature style. */
  kicker: string;
  title: string;
  icon: LucideIcon;
  group: RailGroup;
  service: RouteService;
}

export const ROUTES: RouteDefinition[] = [
  {
    path: "/",
    kicker: "Operations",
    title: "Both pipelines, right now",
    icon: LayoutDashboard,
    group: "overview",
    service: "shell",
  },
  {
    // Both queues on one page, one tab per service (owner, 2026-10-11). The two
    // are still never added together: each tab is its own service's screen.
    path: "/queue",
    kicker: "Needs a person",
    title: "Everything waiting on a person, one tab per service",
    icon: UserCheck,
    group: "overview",
    service: "shell",
  },

  // Phase 1 — provisioning. Board, list, queue.
  {
    path: "/provisioning",
    kicker: "Live credentials",
    title: "Approvals into credentials",
    icon: ShieldAlert,
    group: "provisioning",
    service: "provision",
  },
  {
    path: "/requests",
    kicker: "Requests",
    title: "Every partner this pipeline has touched",
    icon: Layers,
    group: "provisioning",
    service: "provision",
  },
  {
    path: "/activity",
    kicker: "Activity",
    title: "Every stage change, newest first",
    icon: Eye,
    group: "provisioning",
    service: "provision",
  },

  // reply3 — the same three shapes, in the same order.
  {
    path: "/replies",
    kicker: "Replies",
    title: "Sent, not sent, and why",
    icon: MessageSquareReply,
    group: "replies",
    service: "reply3",
  },
  {
    path: "/replies/topics",
    kicker: "Topics",
    title: "What partners write about",
    icon: Tags,
    group: "replies",
    service: "reply3",
  },
  {
    path: "/replies/log",
    kicker: "Decision log",
    title: "One row per ticket and diagnosis",
    icon: ListChecks,
    group: "replies",
    service: "reply3",
  },
  {
    // After the queue it narrows: these are the waiting threads whose fault may be
    // ours, where the next step is our server logs rather than the partner.
    path: "/replies/logs",
    kicker: "Check our logs",
    title: "Threads where the fault may be ours",
    icon: FileSearch,
    group: "replies",
    service: "reply3",
  },

  {
    path: "/endpoints",
    kicker: "Endpoints",
    title: "What the diagnosis engine knows",
    icon: BookMarked,
    group: "reference",
    service: "reply3",
  },
  {
    path: "/about",
    kicker: "About",
    title: "What this dashboard watches, and why it stays quiet",
    icon: Info,
    group: "reference",
    service: "shell",
  },
  {
    path: "/settings",
    kicker: "Settings",
    title: "Connection, theme and what this box will do",
    icon: Settings,
    group: "reference",
    service: "shell",
  },
];

export function routeForPath(pathname: string): RouteDefinition | null {
  if (pathname.startsWith("/requests/")) {
    return {
      path: pathname,
      kicker: "Request",
      title: "One partner, end to end",
      icon: Layers,
      group: "provisioning",
      service: "provision",
    };
  }
  if (pathname.startsWith("/dev/")) {
    return {
      path: pathname,
      kicker: "Kitchen sink",
      title: "Every primitive, every state",
      icon: LayoutDashboard,
      group: "reference",
      service: "shell",
    };
  }
  return ROUTES.find((route) => route.path === pathname) ?? null;
}
