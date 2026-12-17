import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { MeProfile } from "@/context/UserContext";
import OrganisationAdminContactsService from "@/services/OrganisationAdminContacts.service";
import UserProfile from "./UserProfile";

const mocks = vi.hoisted(() => ({
  fetchContacts: vi.fn(),
  user: null as MeProfile | null,
  roles: [] as string[],
}));

vi.mock("@/context/UserContext", () => ({
  useUser: () => ({ user: mocks.user, roles: mocks.roles }),
}));

vi.mock("@/services/OrganisationAdminContacts.service", () => ({
  default: { fetchMyOrganisationAdmins: mocks.fetchContacts },
}));

describe("UserProfile organisation admin contacts", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.user = {
      user_id: "user-1",
      email: "member@example.com",
      organisation_id: "org-1",
      organisation_name: "Owning Organisation",
      first_name: "Member",
      last_name: "User",
      username: "member",
    };
    mocks.roles = ["GENERAL_USER"];
  });

  it("renders all admin names and clickable email addresses", async () => {
    mocks.fetchContacts.mockResolvedValue({
      available: true,
      admins: [
        { display_name: "Alex Admin", email: "alex@example.com" },
        { display_name: "Sam Admin", email: "sam@example.com" },
      ],
    });

    render(<UserProfile />);

    expect(await screen.findByText("Alex Admin")).toBeTruthy();
    expect(screen.getByRole("link", { name: "alex@example.com" }).getAttribute("href"))
      .toBe("mailto:alex@example.com");
    expect(screen.getByText("Sam Admin")).toBeTruthy();
    expect(screen.getByRole("link", { name: "sam@example.com" })).toBeTruthy();
    expect(OrganisationAdminContactsService.fetchMyOrganisationAdmins).toHaveBeenCalledOnce();
  });

  it("hides the contact section when there are no other active admins", async () => {
    mocks.fetchContacts.mockResolvedValue({ available: true, admins: [] });

    render(<UserProfile />);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.queryByText("Organisation admin contacts")).toBeNull();
    expect(screen.queryByText(/No active Organisation Admins/)).toBeNull();
  });

  it("shows a recoverable error if contact lookup fails", async () => {
    mocks.fetchContacts.mockRejectedValue(new Error("Network failure"));

    render(<UserProfile />);

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not load organisation admin contacts",
    );
  });

  it("does not request or display contacts without an organisation", () => {
    mocks.user = { ...mocks.user!, organisation_id: null };

    render(<UserProfile />);

    expect(OrganisationAdminContactsService.fetchMyOrganisationAdmins).not.toHaveBeenCalled();
    expect(screen.queryByText("Organisation admin contacts")).toBeNull();
  });

  it("does not render the contact section for non-owning organisations", async () => {
    mocks.fetchContacts.mockResolvedValue({ available: false, admins: [] });

    render(<UserProfile />);

    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
    expect(screen.queryByText("Organisation admin contacts")).toBeNull();
  });
});
