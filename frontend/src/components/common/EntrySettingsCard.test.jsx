import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, waitFor } from "@testing-library/react";

import { EntrySettingsCard, gateWarning } from "./EntrySettingsCard";

afterEach(() => cleanup());

const cfg = (values = {}) => ({
  values: {
    entry_mode: "observe_then_enter", entry_open_time: "09:50", entry_value_mode: "gate",
    entry_flow_mode: "score", entry_flow_require_data: false, entry_gap_mode: "gate",
    entry_chase_mode: "gate", entry_theme_mode: "score", entry_leveraged_mode: "gate", ...values,
  },
  options: {
    entry_mode: ["observe_then_enter", "legacy"], entry_open_time: ["09:30", "09:50", "10:00"],
    entry_value_mode: ["gate", "score", "off"], entry_flow_mode: ["gate", "score", "off"],
    entry_gap_mode: ["gate", "off"], entry_chase_mode: ["gate", "off"],
    entry_theme_mode: ["gate", "score", "off"], entry_leveraged_mode: ["gate", "off"],
  },
});

describe("EntrySettingsCard", () => {
  it("값 표시 + 변경 시 PUT", async () => {
    const api = {
      runtimeEntryConfigGet: vi.fn(async () => cfg()),
      runtimeEntryConfigPut: vi.fn(async (b) => cfg(b)),
    };
    const v = render(<EntrySettingsCard api={api} />);
    await waitFor(() => expect(v.getByTestId("entry-open-time").value).toBe("09:50"));
    fireEvent.change(v.getByTestId("entry-open-time"), { target: { value: "10:00" } });
    await waitFor(() => expect(api.runtimeEntryConfigPut).toHaveBeenCalledWith({ entry_open_time: "10:00" }));
    await waitFor(() => expect(v.getByTestId("entry-open-time").value).toBe("10:00"));
  });
  it("수급 필수 경고", async () => {
    const api = {
      runtimeEntryConfigGet: vi.fn(async () => cfg({ entry_flow_mode: "gate" })),
      runtimeEntryConfigPut: vi.fn(),
    };
    const v = render(<EntrySettingsCard api={api} />);
    await waitFor(() => expect(v.getByTestId("entry-gate-warning").textContent).toContain("거래 수가 크게 줄"));
  });
  it("legacy 면 게이트 선택 비활성", async () => {
    const api = { runtimeEntryConfigGet: vi.fn(async () => cfg({ entry_mode: "legacy" })), runtimeEntryConfigPut: vi.fn() };
    const v = render(<EntrySettingsCard api={api} />);
    await waitFor(() => expect(v.getByTestId("entry-entry_chase_mode").disabled).toBe(true));
  });
  it("gateWarning none by default", () => { expect(gateWarning(cfg().values)).toBeNull(); });
});
