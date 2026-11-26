import { Link } from "react-router-dom";

import { EmptyState } from "@/components/States";

export function NotFoundScreen() {
  return (
    <EmptyState
      headline="No such screen"
      detail={
        <>
          Nothing is routed here. <Link to="/">Back to the status board</Link>.
        </>
      }
    />
  );
}
