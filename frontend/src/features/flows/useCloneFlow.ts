import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";
import { api, errorText, unwrap } from "../../api/client";
import { useToast } from "../../components/Toasts";

/** Copies a flow (a dry run, like every new flow) and opens the copy. */
export function useCloneFlow() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();
  return async (flowId: number) => {
    try {
      const copy = await unwrap(api.POST("/api/flows/{flow_id}/clone", { params: { path: { flow_id: flowId } } }));
      queryClient.setQueryData(["flow", copy.id], copy);
      queryClient.invalidateQueries({ queryKey: ["flows"] });
      toast.show(`Cloned as ${copy.name}`, { kind: "success" });
      navigate(`/flows/${copy.id}`);
      return true;
    } catch (error) {
      toast.show(errorText(error), { kind: "error", timeout: 8000 });
      return false;
    }
  };
}
