import { useDashboard } from "contexts/DashboardContext";
import { ComponentType, FC, lazy, Suspense, useEffect, useState } from "react";

type State = ReturnType<typeof useDashboard.getState>;

/** After an update the browser may still run the old page, whose files are gone from the server: reload it, once. */
const load = (file: () => Promise<{ default: ComponentType<any> }>) =>
  file().then(
    (m) => {
      sessionStorage.removeItem("reloaded-for-update");
      return m;
    },
    (error) => {
      if (sessionStorage.getItem("reloaded-for-update")) throw error;
      sessionStorage.setItem("reloaded-for-update", "1");
      window.location.reload();
      return new Promise<never>(() => {});
    }
  );

/** A dialog whose code is downloaded the first time it is opened, so the user list itself appears fast. */
export const lazyDialog = (isOpen: (s: State) => boolean, file: () => Promise<{ default: ComponentType<any> }>): FC => {
  const Dialog = lazy(() => load(file));
  return () => {
    const open = useDashboard(isOpen);
    const [wanted, setWanted] = useState(false);
    useEffect(() => {
      if (open) setWanted(true);
    }, [open]);
    return wanted ? (
      <Suspense fallback={null}>
        <Dialog />
      </Suspense>
    ) : null;
  };
};
