// Acceptance reference: openspec/changes/pivot-ring-alexa-camera-health/specs/camera-status-dashboard/spec.md.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AlexaRoutineTemplates } from "@/components/AlexaRoutineTemplates";

describe("Alexa routine guidance", () => {
  it("shows the three supported voice actions and keeps routine execution disabled", () => {
    render(<AlexaRoutineTemplates />);
    expect(screen.getByRole("heading", { name: "Optional Alexa setup" })).toBeVisible();
    expect(screen.getByText(/Alexa, ask SureSight if all my cameras are watching/)).toBeVisible();
    expect(screen.getByText(/Alexa, ask SureSight which camera needs attention/)).toBeVisible();
    expect(screen.getByText(/Alexa, ask SureSight if a package is waiting/)).toBeVisible();
    expect(screen.getByRole("note")).toHaveTextContent(/remains unavailable until verified/);
  });
});
