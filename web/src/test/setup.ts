import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// The suite tests the phone layout unless a test stubs matchMedia. jsdom 31.1 added a real one that reports a
// 1024 px screen, which would switch every screen to its wide layout; without it the app reads "not wide".
Reflect.deleteProperty(window, "matchMedia");

afterEach(() => {
  cleanup();
  sessionStorage.clear();
});
