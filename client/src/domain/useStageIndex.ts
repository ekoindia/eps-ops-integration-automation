import { useMemo } from "react";

import { useMeta } from "@/api/queries";

import { indexStages, viewForStage, type StageIndex, type StageView } from "./stages";

/**
 * The stage table from `/meta`, indexed. Fetched once at startup with an infinite
 * stale time, so calling this from every chip on the screen costs one request.
 */
export function useStageIndex(): StageIndex {
  const meta = useMeta();
  return useMemo(() => indexStages(meta.data?.stages), [meta.data]);
}

export function useStageView(stage: string): StageView {
  const index = useStageIndex();
  return useMemo(() => viewForStage(stage, index), [stage, index]);
}
