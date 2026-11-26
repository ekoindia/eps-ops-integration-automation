/**
 * Intake reasons, in plain English.
 *
 * `reason` is a stable machine-readable slug and the most useful thing on the row.
 * An unknown slug falls back to the slug itself rather than rendering blank — the
 * set is documented but a new one appearing must not produce an empty cell.
 */
export interface ReasonCopy {
  sentence: string;
  whatToDo: string;
}

const REASONS: Record<string, ReasonCopy> = {
  no_credential_email: {
    sentence: "No address to send credentials to",
    whatToDo: "Ask onboarding to resend with the address.",
  },
  credential_email_unreadable: {
    sentence: "An address was there but did not parse",
    whatToDo: "Read the mail — often two addresses, or prose where an address should be.",
  },
  no_csp_code: {
    sentence: "No Eko code in the subject or body",
    whatToDo: "Read the mail; the code may be mistyped.",
  },
  validation_failed: {
    sentence: "The parsed fields failed validation",
    whatToDo: "Read the mail.",
  },
  structure_mismatch: {
    sentence: "None of the expected labels were found",
    whatToDo: "Usually nothing — most mail from this sender is not an approval.",
  },
  sender_mismatch: {
    sentence: "Not from the approval sender",
    whatToDo: "Nothing.",
  },
};

export function reasonCopy(reason: string | null | undefined): ReasonCopy {
  if (!reason) {
    return { sentence: "No reason recorded", whatToDo: "Read the mail." };
  }
  return (
    REASONS[reason] ?? {
      sentence: reason.replace(/_/g, " "),
      whatToDo: "Read the mail.",
    }
  );
}

/**
 * The one reason whose fix is a message to the onboarding team rather than anything
 * in this dashboard — so that row wants a copyable subject line more than a button.
 */
export function fixIsAMessageToOnboarding(reason: string | null | undefined): boolean {
  return reason === "no_credential_email";
}
