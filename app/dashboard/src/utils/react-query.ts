import { QueryClient } from "react-query";

// Remote / mobile links are slow and drop: retry with a growing pause (never a storm), keep what is on screen while retrying,
// and do not refetch on every tab focus when the data is only seconds old.
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 2,
      retryDelay: (attempt) => Math.min(1000 * 2 ** attempt, 8000),
      staleTime: 4000,
      keepPreviousData: true,
    },
  },
});
