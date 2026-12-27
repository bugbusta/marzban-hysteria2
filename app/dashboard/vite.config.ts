import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import svgr from "vite-plugin-svgr";
import tsconfigPaths from "vite-tsconfig-paths";

// https://vitejs.dev/config/
export default defineConfig({
  // changes on every build: language files are requested with it, so a browser can never keep serving an old translation file
  define: { __BUILD_ID__: JSON.stringify(String(Date.now())) },
  build: {
    rollupOptions: {
      output: {
        // what every page needs, in one long-lived file; editors, charts and date pickers load with the dialog that uses them
        manualChunks: (id) =>
          /node_modules\/(react|react-dom|scheduler|@chakra-ui|@emotion|framer-motion|react-query|react-router|react-router-dom|@remix-run|i18next|react-i18next|zustand|dayjs)\//.test(id)
            ? "vendor"
            : undefined,
      },
    },
  },
  plugins: [
    tsconfigPaths(),
    react({
      include: "**/*.tsx",
    }),
    svgr(),
  ],
});
