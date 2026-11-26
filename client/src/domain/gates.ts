import type { Gates } from "@/api/types";

/**
 * The four gates, in the order they appear in the pipeline.
 *
 * These are not warnings in either direction: a laptop with all four off is correct,
 * and a production box with three on is correct. The strip states the fact so an
 * engineer glancing at the board can tell instantly whether this box can mail a partner.
 */
export const GATE_LABELS: {
  key: keyof Gates;
  label: string;
  hint: string;
}[] = [
  {
    key: "allow_account_creation",
    label: "Create account",
    hint: "Creating a real 3scale account — irreversible, and it burns the CSP code.",
  },
  {
    key: "allow_application_accept",
    label: "Accept application",
    hint: "Taking an application live.",
  },
  {
    key: "allow_ip_whitelist",
    label: "Whitelist IP",
    hint: "Adding an IP from a standalone request mail.",
  },
  {
    key: "allow_email_send",
    label: "Send email",
    hint: "Sending the two mails. A sent mail cannot be recalled.",
  },
];
