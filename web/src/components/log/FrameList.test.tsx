import { render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { FrameList } from "@/components/log/FrameList";
import { frame, stubSnapshot } from "@/test/fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it("lists a pass's frames in the order served with time, decoder, bytes, and hex", async () => {
  const fetchMock = stubSnapshot({
    routes: {
      "/telemetry?pass_id=7&limit=500": [
        frame(2, {
          received_at: "2026-12-03T12:16:05Z",
          source: "dec-b",
          length: 2,
          raw_hex: "abcd",
        }),
        frame(1),
      ],
    },
  });
  render(<FrameList passId={7} total={2} />);
  await screen.findByText("12:16:05");
  const rows = screen.getAllByRole("row");
  const first = within(rows[1] as HTMLElement).getAllByRole("cell");
  expect(first.map((cell) => cell.textContent)).toEqual(["12:16:05", "dec-b", "2", "ab cd"]);
  expect(within(rows[2] as HTMLElement).getByText("c0 ff ee")).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("previews 32 bytes and keeps the full hex in the title", async () => {
  const hex = "0a".repeat(40);
  stubSnapshot({ routes: { "/telemetry?pass_id=7&limit=500": [frame(1, { raw_hex: hex })] } });
  render(<FrameList passId={7} total={2} />);
  const cell = await screen.findByTitle(hex);
  expect(cell.textContent).toBe(`${Array(32).fill("0a").join(" ")} …`);
});

it("says when the pass has no stored frames", async () => {
  stubSnapshot({ routes: { "/telemetry?pass_id=7&limit=500": [] } });
  render(<FrameList passId={7} total={2} />);
  expect(await screen.findByText("No frames stored")).toBeInTheDocument();
});

it("shows the error when the frames cannot be loaded", async () => {
  stubSnapshot({});
  render(<FrameList passId={7} total={2} />);
  const message = await screen.findByText(/./, { selector: "p" });
  expect(message).toHaveClass("text-fault");
  expect(message.textContent).not.toBe("");
});

it("notes the newest 500 of the pass's frame count when it exceeds the limit", async () => {
  const frames = Array.from({ length: 500 }, (_, index) => frame(500 - index));
  stubSnapshot({ routes: { "/telemetry?pass_id=7&limit=500": frames } });
  render(<FrameList passId={7} total={732} />);
  expect(await screen.findByText("newest 500 of 732")).toBeInTheDocument();
});

it("has no limit note when the frame count equals the limit", async () => {
  const frames = Array.from({ length: 500 }, (_, index) => frame(500 - index));
  stubSnapshot({ routes: { "/telemetry?pass_id=7&limit=500": frames } });
  render(<FrameList passId={7} total={500} />);
  await screen.findAllByText("c0 ff ee");
  expect(screen.queryByText(/newest 500/)).not.toBeInTheDocument();
});
