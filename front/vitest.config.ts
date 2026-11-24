import { defineConfig, mergeConfig } from "vitest/config";
import vite from "./vite.config";

export default mergeConfig(
  vite,
  defineConfig({
    define: { "import.meta.env.VITE_DATA_MODE": JSON.stringify("demo") },
  }),
);
