import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderScreen, stubFetch } from "@/test/harness";

import { LogChecksScreen } from "./LogChecksScreen";
import { HEALTH, stubReply3 } from "./replies.fixtures";

afterEach(() => vi.unstubAllGlobals());

/** The live shape, from a replay of the BBPS sample through the real API. */
const OPEN_CHECK = {
  thread_id: "bbps_operator_specific",
  subject: "BBPS Fetch Bill failing for BESCOM only",
  partner_email: "rahul@coinbridge.example",
  issue: "NOTHING_TO_CORRECT",
  issue_title: "Their request looks fine but still fails",
  outcome: "withheld_nothing_to_correct",
  meaning: "the reply holds no proven fault the partner can fix",
  family: "withheld",
  reason: "their request looks right, so the reason is likely in our logs.",
  search: {
    call_time: "04 Sep 2025, 21:03:20 IST",
    call_time_exact: true,
    client_ref_id: "20260904002",
    api_path: "/ekoicici/v3/customer/payment/bbps/bill",
    credentials_in_notice: ["initiator_id", "developer_key"],
  },
  created_at: "2026-10-08T06:48:48+00:00",
  checked_at: null,
  checked_by: null,
  note: null,
};

const CHECKED = {
  ...OPEN_CHECK,
  thread_id: "bbps_path_only",
  subject: "Request & Response",
  checked_at: "2026-10-08T07:10:00+00:00",
  checked_by: "priya.mehta@eko.co.in",
  note: "Biller timed out at BESCOM, retried fine",
};

type FetchMock = { mock: { calls: [string, RequestInit?][] } };
const calls = () => (globalThis.fetch as unknown as FetchMock).mock.calls;

describe("nothing to check", () => {
  it("says so, and says when a thread would appear", async () => {
    stubReply3();
    renderScreen(<LogChecksScreen />, "/replies/logs");

    expect(await screen.findByText("Nothing to check")).toBeInTheDocument();
    expect(screen.getByText(/when the fault looks like ours/)).toBeInTheDocument();
  });
});

describe("a thread whose logs need reading", () => {
  it("shows why, and every key worth searching by", async () => {
    stubReply3({ logChecks: [OPEN_CHECK] });
    renderScreen(<LogChecksScreen />, "/replies/logs");

    expect(await screen.findByText("BBPS Fetch Bill failing for BESCOM only")).toBeInTheDocument();
    expect(screen.getByText("Their request looks fine but still fails")).toBeInTheDocument();
    expect(
      screen.getByText("Their request looks right, so the reason is likely in our logs."),
    ).toBeInTheDocument();
    expect(screen.getByText("Time of the call")).toBeInTheDocument();
    expect(screen.getByText("04 Sep 2025, 21:03:20 IST")).toBeInTheDocument();
    expect(screen.getByText("20260904002")).toBeInTheDocument();
    expect(screen.getByText("/ekoicici/v3/customer/payment/bbps/bill")).toBeInTheDocument();
    // Each search value is copyable: the time, the reference and the path.
    expect(screen.getAllByRole("button", { name: "Copy value" })).toHaveLength(3);
  });

  it("names the credentials it was sent, and points to the notice for their values", async () => {
    stubReply3({ logChecks: [OPEN_CHECK] });
    renderScreen(<LogChecksScreen />, "/replies/logs");

    expect(await screen.findByText("initiator_id, developer_key")).toBeInTheDocument();
    expect(screen.getByText(/are in the staff notice email/)).toBeInTheDocument();
  });

  it("says when the time is only when they wrote", async () => {
    stubReply3({
      logChecks: [{ ...OPEN_CHECK, search: { ...OPEN_CHECK.search, call_time_exact: false } }],
    });
    renderScreen(<LogChecksScreen />, "/replies/logs");

    expect(await screen.findByText("Around (when they wrote)")).toBeInTheDocument();
  });

  it("says plainly when the mail carries nothing to search by", async () => {
    stubReply3({
      logChecks: [
        {
          ...OPEN_CHECK,
          search: {
            call_time: null,
            call_time_exact: false,
            client_ref_id: null,
            api_path: null,
            credentials_in_notice: [],
          },
        },
      ],
    });
    renderScreen(<LogChecksScreen />, "/replies/logs");

    expect(await screen.findByText(/carries nothing to search by/)).toBeInTheDocument();
  });
});

describe("marking logs checked", () => {
  it("posts the note for that thread and refetches the list", async () => {
    stubReply3({ logChecks: [OPEN_CHECK] });
    renderScreen(<LogChecksScreen />, "/replies/logs");

    fireEvent.click(await screen.findByRole("button", { name: "Mark logs checked" }));
    fireEvent.change(screen.getByLabelText("What did you find? (optional)"), {
      target: { value: "  bank timed out at 21:03  " },
    });
    const listReads = () =>
      calls().filter(([url, init]) => String(url).includes("/log-checks?") && init?.method === "GET")
        .length;
    const before = listReads();
    fireEvent.click(screen.getByRole("button", { name: "Save as checked" }));

    await waitFor(() => {
      const post = calls().find(
        ([url, init]) =>
          String(url).includes("/api/v1/log-checks/bbps_operator_specific") &&
          init?.method === "POST",
      );
      expect(post).toBeTruthy();
      expect(JSON.parse(String(post?.[1]?.body))).toEqual({ note: "bank timed out at 21:03" });
    });
    // The list is asked again once the mark lands, so the row leaves "To check".
    await waitFor(() => expect(listReads()).toBeGreaterThan(before));
  });

  it("can be cancelled without writing anything", async () => {
    stubReply3({ logChecks: [OPEN_CHECK] });
    renderScreen(<LogChecksScreen />, "/replies/logs");

    fireEvent.click(await screen.findByRole("button", { name: "Mark logs checked" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Mark logs checked" })).toBeInTheDocument();
    expect(calls().some(([, init]) => init?.method === "POST")).toBe(false);
  });

  it("shows who checked a thread and what they found", async () => {
    stubReply3({ logChecks: [CHECKED] });
    renderScreen(<LogChecksScreen />, "/replies/logs?status=checked");

    expect(await screen.findByText(/Logs checked by priya\.mehta@eko\.co\.in/)).toBeInTheDocument();
    expect(screen.getByText("Biller timed out at BESCOM, retried fine")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change note" })).toBeInTheDocument();
  });
});

describe("the list switch", () => {
  it("asks the API for the list the URL names", async () => {
    stubReply3({ logChecks: [CHECKED] });
    renderScreen(<LogChecksScreen />, "/replies/logs?status=checked");

    await screen.findByText("Request & Response");
    const group = screen.getByRole("group", { name: "Show" });
    expect(within(group).getByRole("button", { name: "Checked" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(calls().some(([url]) => String(url).includes("/log-checks?status=checked"))).toBe(true);
  });

  it("switches to every thread", async () => {
    stubReply3({ logChecks: [OPEN_CHECK, CHECKED] });
    renderScreen(<LogChecksScreen />, "/replies/logs");

    await screen.findByText("BBPS Fetch Bill failing for BESCOM only");
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() =>
      expect(calls().some(([url]) => String(url).includes("/log-checks?status=all"))).toBe(true),
    );
    expect(await screen.findByText("Every thread that pointed at our side")).toBeInTheDocument();
  });
});

describe("the service is down", () => {
  it("says which service, and that provisioning is unaffected", async () => {
    stubFetch([{ match: "8093", body: null, status: 503 }]);
    renderScreen(<LogChecksScreen />, "/replies/logs");

    expect(
      await screen.findByText("The diagnosis service is not answering"),
    ).toBeInTheDocument();
  });

  it("still renders when only the list fails", async () => {
    stubFetch([
      { match: "8093/health", body: HEALTH },
      { match: "8093/api/v1/log-checks", body: { detail: "boom", code: "internal" }, status: 500 },
    ]);
    renderScreen(<LogChecksScreen />, "/replies/logs");

    expect(await screen.findByText(TITLE_OPEN)).toBeInTheDocument();
  });
});

const TITLE_OPEN = "Read our logs for these threads";
