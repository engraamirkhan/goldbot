import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// The suite tests the phone layout unless a test stubs matchMedia. jsdom 31.1 added a real one that reports a
// 1024 px screen, which would switch every screen to its wide layout; without it the app reads "not wide".
Reflect.deleteProperty(window, "matchMedia");

// The default wait is 1 s, which a file's first render can exceed on a loaded machine (seen in local CI, 2026-12-25).
configure({ asyncUtilTimeout: 3000 });

afterEach(() => {
  cleanup();
  sessionStorage.clear();
});
