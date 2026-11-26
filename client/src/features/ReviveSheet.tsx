import { Button } from "@/components/Button";
import { Checklist, Sheet } from "@/components/Sheet";

/**
 * The confirmation before reviving a parked request, shared by the two screens
 * that offer the action.
 *
 * The checklist names the CSP code rather than saying "the stage": both screens
 * have the code in scope, and a confirmation that names the exact partner it is
 * about is strictly better than one that does not — this dialog is the last thing
 * between a mis-click and a browser session against the shared 3scale account.
 *
 * The copy says **"Retry on next run"**, never "Retry now". Revive moves the row
 * to FAILED and resets its attempts; it runs nothing. A button promising an
 * immediate retry would be describing something the API cannot do.
 */
export function ReviveSheet({
  open,
  cspCode,
  onClose,
  onConfirm,
}: {
  open: boolean;
  cspCode: string;
  onClose: () => void;
  onConfirm: () => void;
}) {
  return (
    <Sheet
      open={open}
      kicker="Retry · parked"
      title="This will resume on the next hourly run"
      onClose={onClose}
      actions={
        <>
          <Button variant="quiet" onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="primary"
            onClick={() => {
              onClose();
              onConfirm();
            }}
          >
            Retry on next run
          </Button>
        </>
      }
    >
      <Checklist
        items={[
          `${cspCode} moves from PARKED to FAILED and its attempt counter is reset.`,
          "Nothing happens immediately. It is picked up by the next hourly tick, inside 09:00–19:00 IST.",
          "It resumes from the furthest stage it reached — it will not re-create an account that already exists.",
        ]}
      />
    </Sheet>
  );
}
