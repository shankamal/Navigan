"use client";
import "./workspace-navigation.css";
import "./workspace-backdrop.css";
import "./global-topbar.css";
import packageInfo from "../../../package.json";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useCustomers } from "@/modules/customer-management/hooks/queries";
import { useEnvironments } from "@/modules/environment-management/hooks/queries";
import { IntentLink as Link } from "@/shared/components/intent-link";
import {
  useWorkspacePage,
  WorkspacePageProvider,
} from "./workspace-page-context";
import { usePathname } from "next/navigation";
import {
  WorkspaceScopeProvider,
  useWorkspaceScope,
} from "./workspace-scope-context";
import {
  ArrowRightLeft,
  Building2,
  CloudCog,
  ChevronRight,
  ChevronDown,
  CircleArrowUp,
  Gauge,
  Bell,
  Search,
  LayoutGrid,
  Layers3,
  LayersPlus,
  LogOut,
  Menu,
  Network,
  Workflow,
  X,
  House,
  ListTodo,
  Wrench,
  PackageCheck,
  Activity,
  CalendarClock,
  Settings,
} from "lucide-react";
import { useAuth } from "@/shared/auth/auth-provider";
import type { PlatformRole } from "@/shared/auth/claims";
import {
  hasPermission,
  isMigrationPreviewEnabled,
  type PlatformPermission,
} from "@/shared/auth/permissions";
import { signOut } from "@/shared/auth/session";
import { prefetchWorkspaceData } from "@/shared/performance/prefetch-workspace-data";

const appVersion = packageInfo.version;

interface NavigationItem {
  href: string;
  label: string;
  icon: typeof Gauge;
  permission: PlatformPermission;
  requiredRole?: PlatformRole;
  unavailable?: boolean;
  additionalPermissions?: readonly PlatformPermission[];
}

const DEFAULT_SIDEBAR_WIDTH = 248;
const MIN_SIDEBAR_WIDTH = 220;
const MAX_SIDEBAR_WIDTH = 300;
const SIDEBAR_WIDTH_STORAGE_KEY = "navigan.sidebarWidth";

// Shared information architecture; permissions still determine the visible actions.
const navigationGroups: ReadonlyArray<{
  label: string;
  items: readonly NavigationItem[];
}> = [
  {
    label: "Workspace",
    items: [
      {
        href: "/dashboard",
        label: "Overview",
        icon: House,
        permission: "dashboard.platform.view",
      },
      {
        href: "/my-work",
        label: "My Work",
        icon: ListTodo,
        permission: "workqueue.own.view",
        additionalPermissions: [
          "customer.review",
          "environment.review",
          "cluster.review",
          "remediation.review",
          "cluster.upgrade.approve",
        ],
      },
    ],
  },
  {
    label: "Resource Management",
    items: [
      {
        href: "/customers",
        label: "Customers",
        icon: Building2,
        permission: "customer.view",
      },
      {
        href: "/cloud-accounts",
        label: "Cloud Accounts",
        icon: CloudCog,
        permission: "environment.create",
        additionalPermissions: ["environment.review"],
      },
      {
        href: "/environments",
        label: "Environments",
        icon: Layers3,
        permission: "environment.view",
      },
      {
        href: "/environment-v2",
        label: "Environment-2.0",
        icon: LayersPlus,
        permission: "environment.create",
        requiredRole: "CLOUD_ENGINEER",
      },
      {
        href: "/clusters",
        label: "Clusters",
        icon: Network,
        permission: "cluster.view",
      },
    ],
  },
  {
    label: "Migration & Modernization",
    items: [
      {
        href: "/migrations",
        label: "Migration",
        icon: ArrowRightLeft,
        permission: "migration.view",
      },
      {
        href: "/app-transformation",
        label: "Application Modernization",
        icon: Workflow,
        permission: "dashboard.platform.view",
      },
    ],
  },
  {
    label: "Platform Maintenance",
    items: [
      {
        href: "/upgrades",
        label: "Upgrades",
        icon: CircleArrowUp,
        permission: "dashboard.platform.view",
      },
      {
        href: "/upgrades/patching",
        label: "Patching",
        icon: PackageCheck,
        permission: "dashboard.platform.view",
      },
      {
        href: "/upgrades/utilities",
        label: "System Utilities",
        icon: Wrench,
        permission: "dashboard.platform.view",
      },
    ],
  },
  {
    label: "Operations & Observability",
    items: [
      {
        href: "/monitoring",
        label: "Monitoring & Health",
        icon: Activity,
        permission: "dashboard.platform.view",
        unavailable: true,
      },
      {
        href: "/jobs",
        label: "Jobs & Activity",
        icon: CalendarClock,
        permission: "dashboard.platform.view",
        unavailable: true,
      },
    ],
  },
  {
    label: "Settings",
    items: [
      {
        href: "/settings-help",
        label: "Settings & Help",
        icon: Settings,
        permission: "dashboard.platform.view",
      },
    ],
  },
];

function canViewItem(
  identity: ReturnType<typeof useAuth>["identity"],
  item: NavigationItem,
) {
  if (item.requiredRole && !identity?.roles.includes(item.requiredRole))
    return false;
  return (
    canViewNavigation(identity, item.permission) ||
    item.additionalPermissions?.some((permission) =>
      canViewNavigation(identity, permission),
    )
  );
}

function canViewNavigation(
  identity: ReturnType<typeof useAuth>["identity"],
  permission: PlatformPermission,
) {
  return (
    hasPermission(identity, permission) ||
    (permission === "migration.view" && isMigrationPreviewEnabled())
  );
}

type BreadcrumbEntry = {
  label: string;
  href?: string;
};

function humanizeIdentifier(value: string) {
  return decodeURIComponent(value).replaceAll("-", " ");
}

function workspaceBreadcrumbs(pathname: string): BreadcrumbEntry[] {
  const parts = pathname.split("/").filter(Boolean);
  const [root, id, leaf] = parts;
  const crumbs: BreadcrumbEntry[] = [{ label: "Home", href: "/dashboard" }];
  if (["/upgrades/utilities", "/upgrades/patching"].includes(pathname))
    return [
      ...crumbs,
      { label: "Platform Maintenance" },
      {
        label: pathname.endsWith("patching") ? "Patching" : "System Utilities",
      },
    ];

  if (!root || root === "dashboard") {
    return [...crumbs, { label: "Platform Dashboard" }];
  }

  const rootLabels: Record<string, string> = {
    "my-work": "My Work",
    "settings-help": "Settings & Help",
    customers: "Customers",
    environments: "Environments",
    "environment-v2": "Environment-2.0",
    "cloud-accounts": "Cloud Accounts",
    clusters: "Clusters",
    onboarding: "Cluster Onboarding",
    migrations: "Migrations",
    "app-transformation": "Application Modernization",
    upgrades: "Upgrades",
    "operational-health": "Operational Health",
    approvals: "Approvals",
    about: "About Navigan",
  };
  const rootLabel = rootLabels[root] ?? humanizeIdentifier(root);
  crumbs.push({ label: rootLabel, href: `/${root}` });

  if (!id)
    return crumbs.map((crumb, index) =>
      index === crumbs.length - 1 ? { label: crumb.label } : crumb,
    );

  const staticSecondLevel: Record<string, Record<string, string>> = {
    customers: {
      new: "New Customer",
    },
    "environment-v2": { new: "New Environment" },
    environments: {
      new: "New Environment",
      reviews: "Environment Reviews",
      remediations: "Bootstrap Remediation",
    },
    clusters: {
      new: "Create Cluster",
      reviews: "Cluster Reviews",
      operations: "Cluster Operations",
    },
    migrations: {
      new: "New Migration Assessment",
    },
  };

  const staticLabel = staticSecondLevel[root]?.[id];
  if (staticLabel) {
    crumbs.push({ label: staticLabel });
    return crumbs;
  }

  const objectLabel =
    root === "customers"
      ? "Customer " + id
      : root === "environments"
        ? "Environment " + id
        : root === "clusters"
          ? "Cluster " + id
          : root === "migrations"
            ? "Assessment " + id
            : humanizeIdentifier(id);

  crumbs.push({
    label: objectLabel,
    href: leaf ? `/${root}/${id}` : undefined,
  });

  if (!leaf) return crumbs;

  const leafLabels: Record<string, string> = {
    edit: "Edit",
    review: "Review",
    discovery: "Source Discovery",
    "source-access": "Source Access",
    plan: "Migration Workspace",
    scope: "Select Scope",
    target: "Target Selection",
    compatibility: "Compatibility Assessment",
    execute: "Execution",
    access: "Access",
    operations: "Operations",
    components: "Platform Components",
  };
  crumbs.push({ label: leafLabels[leaf] ?? humanizeIdentifier(leaf) });
  return crumbs;
}

function AccountMenu() {
  const { identity } = useAuth();
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const close = (event: MouseEvent) => {
      if (!menu.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  if (!identity) return null;
  return (
    <div className="account-menu" ref={menu}>
      <button
        type="button"
        className="account-trigger"
        aria-label={`Open account menu for ${identity.displayName}`}
        aria-expanded={open}
        aria-haspopup="menu"
        onClick={() => setOpen((current) => !current)}
      >
        <span className="avatar" aria-hidden="true">
          {identity.displayName.slice(0, 2).toUpperCase()}
        </span>
        <ChevronDown size={15} aria-hidden="true" />
      </button>
      {open && (
        <div className="account-popover" role="menu">
          <div className="account-identity">
            <strong>{identity.displayName}</strong>
            <span>
              {identity.roles
                .filter((role) => role !== "SERVICE")
                .map((role) => role.replaceAll("_", " ").toLowerCase())
                .join(" · ") || "No platform role"}
            </span>
          </div>
          <button
            type="button"
            role="menuitem"
            className="account-action"
            onClick={() => void signOut()}
          >
            <LogOut size={16} />
            Sign out
          </button>
        </div>
      )}
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <WorkspaceScopeProvider>
      <WorkspacePageProvider>
        <AppShellContent>{children}</AppShellContent>
      </WorkspacePageProvider>
    </WorkspaceScopeProvider>
  );
}
function AppShellContent({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const pathname = usePathname();
  const { identity } = useAuth();
  const scope = useWorkspaceScope();
  const { setHeaderTarget } = useWorkspacePage();
  const [searchText, setSearchText] = useState("");
  const customersQuery = useCustomers({
    page: 0,
    pageSize: 100,
    status: "ACTIVE",
    sort: "name,asc",
  });
  const environmentsQuery = useEnvironments({
    page: 0,
    pageSize: 100,
    status: "ACTIVE",
    sort: "environmentName,asc",
    ...(scope.customerId !== "all" ? { customerId: scope.customerId } : {}),
  });
  const customers = customersQuery.data?.items ?? [];
  const environments = (environmentsQuery.data?.items ?? []).filter(
    (environment) =>
      scope.customerId === "all" || environment.customerId === scope.customerId,
  );
  const selectedEnvironmentValid =
    scope.environmentId === "all" ||
    environments.some(
      (environment) => environment.environmentId === scope.environmentId,
    );
  const [expanded, setExpanded] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [resizingSidebar, setResizingSidebar] = useState(false);
  const [sidebarWidth, setSidebarWidth] = useState(DEFAULT_SIDEBAR_WIDTH);
  const activeNavigationGroups = navigationGroups;
  const current = activeNavigationGroups
    .flatMap((group) => group.items)
    .filter((item) => !item.unavailable && canViewItem(identity, item))
    .toSorted((left, right) => right.href.length - left.href.length)
    .find(
      (item) =>
        pathname === item.href ||
        (item.href !== "/" && pathname.startsWith(item.href + "/")),
    );
  const breadcrumbs = workspaceBreadcrumbs(pathname);
  const [isLocalDev, setIsLocalDev] = useState(false);
  const warmWorkspace = useCallback(
    (href: string) => {
      void prefetchWorkspaceData(queryClient, href);
    },
    [queryClient],
  );
  const updateSidebarWidth = useCallback((width: number) => {
    const next = Math.min(
      MAX_SIDEBAR_WIDTH,
      Math.max(MIN_SIDEBAR_WIDTH, Math.round(width)),
    );
    setSidebarWidth(next);
    window.localStorage.setItem(SIDEBAR_WIDTH_STORAGE_KEY, String(next));
  }, []);
  useEffect(() => {
    const saved = Number(
      window.localStorage.getItem(SIDEBAR_WIDTH_STORAGE_KEY),
    );
    if (Number.isFinite(saved) && saved >= MIN_SIDEBAR_WIDTH) {
      setSidebarWidth(Math.min(MAX_SIDEBAR_WIDTH, saved));
    }
  }, []);
  useEffect(() => {
    if (!resizingSidebar) return;
    const resize = (event: PointerEvent) => updateSidebarWidth(event.clientX);
    const finish = () => setResizingSidebar(false);
    const previousCursor = document.body.style.cursor;
    const previousSelection = document.body.style.userSelect;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    window.addEventListener("pointermove", resize);
    window.addEventListener("pointerup", finish, { once: true });
    return () => {
      window.removeEventListener("pointermove", resize);
      window.removeEventListener("pointerup", finish);
      document.body.style.cursor = previousCursor;
      document.body.style.userSelect = previousSelection;
    };
  }, [resizingSidebar, updateSidebarWidth]);
  useEffect(() => {
    if (!selectedEnvironmentValid) scope.setEnvironmentId("all");
  }, [scope, selectedEnvironmentValid]);
  useEffect(() => {
    if (
      pathname.startsWith("/migrations") ||
      !canViewNavigation(identity, "migration.view")
    )
      return;
    const timeout = window.setTimeout(
      () => warmWorkspace("/migrations"),
      4_000,
    );
    return () => window.clearTimeout(timeout);
  }, [identity, pathname, warmWorkspace]);
  useEffect(() => {
    setIsLocalDev(
      ["localhost", "127.0.0.1"].includes(window.location.hostname),
    );
  }, []);
  useEffect(() => {
    const header = document.querySelector<HTMLElement>(
      ".app-shell > header.topbar",
    );
    const shell = header?.parentElement;
    if (!header || !shell) return;
    const updateHeight = () => {
      shell.style.setProperty(
        "--workspace-topbar-height",
        `${header.getBoundingClientRect().height}px`,
      );
    };
    updateHeight();
    const observer =
      typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(updateHeight)
        : undefined;
    observer?.observe(header);
    window.addEventListener("resize", updateHeight);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", updateHeight);
      shell.style.removeProperty("--workspace-topbar-height");
    };
  }, []);
  return (
    <div
      className={`app-shell light-navigation ${pathname === "/about" ? "about-shell" : ""} ${pathname === "/dashboard" ? "dashboard-shell" : ""} ${collapsed ? "navigation-collapsed" : ""} ${resizingSidebar ? "navigation-resizing" : ""}`}
      style={
        {
          "--workspace-sidebar-width": `${sidebarWidth}px`,
        } as CSSProperties
      }
    >
      <a className="skip-link" href="#main-content">
        Skip to content
      </a>
      <header className="topbar navigan-global-topbar">
        <button
          type="button"
          className="navigan-menu-toggle"
          aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
          aria-expanded={!collapsed}
          onClick={() => {
            if (window.matchMedia?.("(max-width: 1024px)").matches) {
              setExpanded((current) => !current);
            } else {
              setCollapsed((current) => !current);
            }
          }}
        >
          <Menu size={19} aria-hidden="true" />
        </button>

        <Link
          href="/dashboard"
          className="navigan-topbar-brand"
          aria-label="Navigan home"
        >
          <span className="navigan-wordmark">
            <span className="navigan-wordmark-n">N</span>
            <span>avigan</span>
          </span>
        </Link>

        <span className="navigan-topbar-divider" aria-hidden="true" />
        <span className="platform-title">Container Platform Management</span>

        <div className="navigan-topbar-scope" aria-label="Workspace scope">
          <label>
            <span>Customer</span>
            <div className="navigan-topbar-select">
              <Building2 size={15} aria-hidden="true" />
              <select
                aria-label="Global customer scope"
                value={scope.customerId}
                onChange={(event) => {
                  scope.setCustomerId(event.target.value);
                  scope.setEnvironmentId("all");
                }}
              >
                <option value="all">All Customers</option>
                {customers.map((customer) => (
                  <option key={customer.customerId} value={customer.customerId}>
                    {customer.name}
                  </option>
                ))}
              </select>
            </div>
          </label>

          <span
            className="navigan-topbar-divider scope-divider"
            aria-hidden="true"
          />

          <label>
            <span>Environment</span>
            <div className="navigan-topbar-select">
              <Layers3 size={15} aria-hidden="true" />
              <select
                aria-label="Global environment scope"
                value={selectedEnvironmentValid ? scope.environmentId : "all"}
                onChange={(event) => scope.setEnvironmentId(event.target.value)}
              >
                <option value="all">All Environments</option>
                {environments.map((environment) => (
                  <option
                    key={environment.environmentId}
                    value={environment.environmentId}
                  >
                    {environment.environmentName}
                  </option>
                ))}
              </select>
            </div>
          </label>
        </div>

        <div className="navigan-global-search">
          <Search size={16} aria-hidden="true" />
          <input
            type="search"
            aria-label="Search Navigan"
            placeholder="Search customers, environments, clusters, plans..."
            value={searchText}
            onChange={(event) => setSearchText(event.target.value)}
          />
          <span className="navigan-search-shortcut" aria-hidden="true">
            ⌘ K
          </span>
        </div>

        <button
          type="button"
          className="navigan-notification-button"
          aria-label="Notifications"
          title="Notifications"
        >
          <Bell size={18} aria-hidden="true" />
        </button>

        <div className="topbar-account">
          <div className="signed-in-user">
            <strong>{identity?.displayName ?? "Secure access"}</strong>
            {identity && (
              <span>
                {identity.roles
                  .filter((role) => role !== "SERVICE")
                  .map((role) =>
                    role
                      .replaceAll("_", " ")
                      .toLowerCase()
                      .replace(/\b\w/g, (letter) => letter.toUpperCase()),
                  )
                  .join(" · ") || "No platform role"}
              </span>
            )}
          </div>
          {isLocalDev && <span className="workspace-environment">DEV</span>}
          <AccountMenu />
        </div>
      </header>
      <div className="shell-body">
        <aside
          id="platform-navigation"
          className={`sidebar ${expanded ? "expanded" : ""}`}
        >
          <div
            className="sidebar-resize-handle"
            role="separator"
            aria-label="Resize navigation"
            aria-orientation="vertical"
            aria-valuemin={MIN_SIDEBAR_WIDTH}
            aria-valuemax={MAX_SIDEBAR_WIDTH}
            aria-valuenow={sidebarWidth}
            tabIndex={collapsed ? -1 : 0}
            onPointerDown={(event) => {
              if (collapsed) return;
              event.preventDefault();
              setResizingSidebar(true);
            }}
            onDoubleClick={() => updateSidebarWidth(DEFAULT_SIDEBAR_WIDTH)}
            onKeyDown={(event) => {
              const next =
                event.key === "ArrowLeft"
                  ? sidebarWidth - 8
                  : event.key === "ArrowRight"
                    ? sidebarWidth + 8
                    : event.key === "Home"
                      ? MIN_SIDEBAR_WIDTH
                      : event.key === "End"
                        ? MAX_SIDEBAR_WIDTH
                        : undefined;
              if (next === undefined) return;
              event.preventDefault();
              updateSidebarWidth(next);
            }}
          />
          <div className="sidebar-heading">
            <LayoutGrid size={17} aria-hidden="true" />
            <span>Workspace</span>
          </div>
          <div className="sidebar-navigation">
            <nav
              className="sidebar-menu-scroll"
              aria-label="Platform modules"
              tabIndex={0}
            >
              {activeNavigationGroups.map((group) => {
                const items = group.items.filter((item) =>
                  canViewItem(identity, item),
                );
                if (!items.length) return null;
                return (
                  <div className="clustered-nav-group" key={group.label}>
                    {group.label !== "Workspace" && (
                      <p className="nav-section">{group.label}</p>
                    )}
                    {items.map((item) => {
                      const selected = current === item;
                      if (item.unavailable)
                        return (
                          <span
                            key={item.href}
                            className="nav-item nav-item-unavailable"
                            aria-disabled="true"
                            title={`${item.label} — not available yet`}
                          >
                            <item.icon size={19} aria-hidden="true" />
                            <span>{item.label}</span>
                            <small>Planned</small>
                          </span>
                        );
                      return (
                        <Link
                          key={`${group.label}-${item.label}`}
                          href={item.href}
                          className={`nav-item ${selected ? "selected" : ""}`}
                          title={item.label}
                          aria-current={selected ? "page" : undefined}
                          onClick={() => setExpanded(false)}
                          onMouseEnter={() => warmWorkspace(item.href)}
                          onFocus={() => warmWorkspace(item.href)}
                          onTouchStart={() => warmWorkspace(item.href)}
                        >
                          <item.icon size={19} aria-hidden="true" />
                          <span>{item.label}</span>
                        </Link>
                      );
                    })}
                  </div>
                );
              })}
            </nav>
          </div>
          <div className="sidebar-footer sidebar-utilities">
            <Link
              href="/about"
              className="sidebar-about"
              aria-label="About Navigan"
              title={`About Navigan · application version ${appVersion}`}
              aria-current={pathname === "/about" ? "page" : undefined}
              onClick={() => setExpanded(false)}
            >
              <span className="sidebar-version-full">
                Navigan · v{appVersion}
              </span>
              <span className="sidebar-version-compact" aria-hidden="true">
                v{appVersion}
              </span>
            </Link>
          </div>
        </aside>
        <div className="content-column">
          {pathname !== "/about" && (
            <header
              className="workspace-capability-header"
              aria-label="Capability header"
            >
              <nav className="breadcrumb" aria-label="Breadcrumb">
                {breadcrumbs.map((crumb, index) => (
                  <span
                    className="breadcrumb-segment"
                    key={crumb.label + index}
                  >
                    {index > 0 && <ChevronRight size={14} aria-hidden="true" />}
                    {crumb.href ? (
                      <Link href={crumb.href}>{crumb.label}</Link>
                    ) : (
                      <span aria-current="page">{crumb.label}</span>
                    )}
                  </span>
                ))}
              </nav>
              <div
                key={pathname}
                ref={setHeaderTarget}
                className="workspace-heading-slot"
              />
            </header>
          )}
          <main id="main-content" tabIndex={-1}>
            {children}
          </main>
          {pathname !== "/about" && (
            <footer className="app-footer">
              <span>Navigan</span>
              <span>Customer identity and governance</span>
            </footer>
          )}
        </div>
      </div>
    </div>
  );
}
