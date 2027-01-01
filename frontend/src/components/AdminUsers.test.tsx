import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api/client";
import AdminUsers from "./AdminUsers";

afterEach(() => vi.restoreAllMocks());

function setup(
  localUsersEnabled = true,
  accounts?: Awaited<ReturnType<typeof api.listUsers>>,
  localUserCreationEnabled?: boolean,
) {
  vi.spyOn(api, "listPeople").mockResolvedValue({
    users: [],
    page: 1,
    size: 25,
    total: 0,
    total_pages: 0,
  });
  vi.spyOn(api, "listUsers").mockResolvedValue(
    accounts ?? [
      {
        username: "alice",
        user_id: "local:alice",
        email: "alice@example.com",
        role: "user",
        active: true,
        created_at: "",
        updated_at: "",
      },
    ],
  );
  vi.spyOn(api, "getOperationLimit").mockResolvedValue({
    limit: 5,
    remaining: 5,
    retry_after: 0,
  });
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <AdminUsers
        localUsersEnabled={localUsersEnabled}
        localUserCreationEnabled={localUserCreationEnabled}
      />
    </QueryClientProvider>,
  );
  return client;
}

it("keeps the read-only people directory available when local accounts are disabled", async () => {
  setup(false);
  expect(
    await screen.findByRole("region", { name: "People directory" }),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Add user" }),
  ).not.toBeInTheDocument();
  expect(api.listUsers).not.toHaveBeenCalled();
});

it("hides only the add form when creating local accounts is turned off", async () => {
  setup(true, undefined, false);
  expect(
    await screen.findByRole("button", { name: "Reset password" }),
  ).toBeEnabled();
  expect(screen.getByRole("region", { name: "Local accounts" })).toBeVisible();
  expect(
    screen.queryByRole("heading", { name: "Add local user" }),
  ).not.toBeInTheDocument();
});

it("offers the add form by default, without instruction boxes", async () => {
  setup();
  expect(await screen.findByRole("button", { name: "Add user" })).toBeEnabled();
  expect(screen.queryByText("When to use this")).not.toBeInTheDocument();
});

it("shows reset errors in the modal, enforces the length limit and clears errors on reopening", async () => {
  vi.spyOn(api, "updateUser").mockRejectedValue(
    new Error("Password service unavailable"),
  );
  setup();
  fireEvent.click(
    await screen.findByRole("button", { name: "Reset password" }),
  );
  const dialog = screen.getByRole("dialog");
  const input = within(dialog).getByLabelText("New password");
  expect(input).toHaveAttribute("maxlength", "256");
  fireEvent.change(input, { target: { value: "synthetic-password" } });
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Reset password" }),
  );
  expect(await within(dialog).findByRole("alert")).toHaveTextContent(
    "Password service unavailable",
  );
  fireEvent.click(within(dialog).getByText("Cancel"));
  fireEvent.click(screen.getByRole("button", { name: "Reset password" }));
  expect(
    within(screen.getByRole("dialog")).queryByText(
      "Password service unavailable",
    ),
  ).not.toBeInTheDocument();
});

it("explains a mutation cooldown inside the open reset dialog", async () => {
  const client = setup();
  fireEvent.click(
    await screen.findByRole("button", { name: "Reset password" }),
  );
  act(() =>
    client.setQueryData(["key-operation-limit"], {
      limit: 5,
      remaining: 0,
      retry_after: 30,
    }),
  );
  expect(
    await within(screen.getByRole("dialog")).findByRole("alert"),
  ).toHaveTextContent("30 seconds");
  expect(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Reset password",
    }),
  ).toBeDisabled();
});

it("shows long account lists one page at a time", async () => {
  const accounts = Array.from({ length: 30 }, (_, index) => ({
    username: `user${String(index).padStart(2, "0")}`,
    user_id: `local:user${index}`,
    email: `user${index}@example.com`,
    role: "user" as const,
    active: true,
    created_at: "",
    updated_at: "",
  }));
  setup(true, accounts);
  expect(await screen.findByText("user00")).toBeInTheDocument();
  expect(screen.queryByText("user25")).not.toBeInTheDocument();
  expect(screen.getByText("Page 1 of 2")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Next accounts page" }));
  expect(screen.getByText("user25")).toBeInTheDocument();
  expect(screen.queryByText("user00")).not.toBeInTheDocument();
});
