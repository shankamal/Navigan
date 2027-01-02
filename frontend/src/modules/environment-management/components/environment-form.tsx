"use client";
import "./environment-workspace.css";
import "./environment-form-studio.css";
import Link from "next/link";
import { ProviderBadges } from "@/modules/customer-management/components/customer-badges";
import { useCallback, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  Building2,
  CheckCircle2,
  Eye,
  GitBranch,
  Save,
  Send,
  ShieldCheck,
} from "lucide-react";
import { apiClient, ApiError, parseResponse } from "@/shared/api/client";
import { listSchema as customerListSchema } from "@/modules/customer-management/model/types";
import { hasPermission } from "@/shared/auth/permissions";
import { useAuth } from "@/shared/auth/auth-provider";
import {
  Button,
  ErrorNotice,
  Loading,
  PageHeading,
} from "@/shared/components/ui";
import {
  useEnvironment,
  useMetadata,
  useConfigurationSchema,
} from "../hooks/queries";
import { environments } from "../services/environments";
import {
  distributions,
  type AwsDiscovery,
  type Environment,
  type EnvironmentInput,
  type JsonValue,
  type Provider,
} from "../model/types";
import { cleanConfiguration } from "./configuration-fields";
import {
  AwsDiscoveryPanel,
  type BootstrapRequestReference,
  type WizardDraft,
} from "./aws-discovery-panel";

const containerPlatformCatalogue = [
  {
    group: "Amazon Web Services",
    options: [
      {
        value: "AWS/EKS",
        label: "AWS / EKS",
        supported: true,
      },
      {
        value: "AWS/ECS",
        label: "AWS / Elastic Container Service (ECS)",
        supported: false,
      },
    ],
  },
  {
    group: "Microsoft Azure",
    options: [
      {
        value: "AZURE/AKS",
        label: "Azure / Kubernetes Service (AKS)",
        supported: false,
      },
      {
        value: "AZURE/CONTAINER_APPS",
        label: "Azure / Container Apps",
        supported: false,
      },
    ],
  },
  {
    group: "Google Cloud",
    options: [
      {
        value: "GCP/GKE",
        label: "Google / Kubernetes Engine (GKE)",
        supported: false,
      },
      { value: "GCP/CLOUD_RUN", label: "Google / Cloud Run", supported: false },
    ],
  },
  {
    group: "Red Hat",
    options: [
      {
        value: "REDHAT/OPENSHIFT",
        label: "Red Hat OpenShift Container Platform",
        supported: false,
      },
      {
        value: "AWS/ROSA",
        label: "Red Hat OpenShift Service on AWS (ROSA)",
        supported: false,
      },
      {
        value: "AZURE/ARO",
        label: "Azure Red Hat OpenShift (ARO)",
        supported: false,
      },
      { value: "REDHAT/OSD", label: "OpenShift Dedicated", supported: false },
    ],
  },
  {
    group: "Enterprise and managed platforms",
    options: [
      {
        value: "OCI/OKE",
        label: "Oracle Kubernetes Engine (OKE)",
        supported: false,
      },
      {
        value: "IBM/IKS",
        label: "IBM Cloud Kubernetes Service",
        supported: false,
      },
      {
        value: "IBM/ROKS",
        label: "Red Hat OpenShift on IBM Cloud",
        supported: false,
      },
      {
        value: "VMWARE/TANZU",
        label: "VMware Tanzu Kubernetes Grid",
        supported: false,
      },
      { value: "SUSE/RANCHER", label: "SUSE Rancher", supported: false },
    ],
  },
  {
    group: "Open-source distributions",
    options: [
      {
        value: "CNCF/KUBERNETES",
        label: "CNCF Kubernetes / kubeadm",
        supported: false,
      },
      { value: "CNCF/K3S", label: "K3s", supported: false },
      { value: "CNCF/RKE2", label: "RKE2", supported: false },
      { value: "CNCF/MICROK8S", label: "Canonical MicroK8s", supported: false },
    ],
  },
] as const;

function record(value: unknown): Record<string, JsonValue> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, JsonValue>)
    : {};
}

function configurationCostCenter(
  configuration: EnvironmentInput["configuration"],
) {
  const tags = configuration.tags;
  if (!tags || typeof tags !== "object" || Array.isArray(tags)) return "";
  return typeof tags.CostCenter === "string" ? tags.CostCenter : "";
}

function baselineSummary(
  configuration: EnvironmentInput["configuration"],
): [string, string][] {
  const n = record(configuration.network),
    sec = record(configuration.security),
    iam = record(configuration.iam);
  const list = (v: JsonValue | undefined, key: string) =>
    Array.isArray(v)
      ? v
          .map((x) => String(record(x)[key] || ""))
          .filter(Boolean)
          .sort()
          .join(", ") || "Not selected"
      : "Not selected";
  const value = (v: JsonValue | undefined) => String(v || "Not selected");
  return [
    ["VPC", value(record(n.vpc).vpcId)],
    ["Cluster subnets", list(n.clusterSubnets, "subnetId")],
    ["Node subnets", list(n.nodeSubnets, "subnetId")],
    [
      "Cluster security groups",
      list(sec.clusterSecurityGroups, "securityGroupId"),
    ],
    ["Node security groups", list(sec.nodeSecurityGroups, "securityGroupId")],
    ["Cluster IAM role", value(record(iam.clusterRole).roleArn)],
    ["Node IAM role", value(record(iam.nodeRole).roleArn)],
    [
      "Encryption key",
      value(record(record(configuration.encryption).nodeVolumeKmsKey).keyArn),
    ],
    [
      "Private connectivity",
      value(record(configuration.connectivity).egressMode),
    ],
  ];
}
function RevisionDiff({
  previous,
  next,
}: {
  previous: Environment;
  next: EnvironmentInput;
}) {
  const summary = (v: Environment | EnvironmentInput): [string, string][] => [
    ["Environment", v.environmentName],
    ["Type", v.environmentType],
    ["Description", v.description || "None"],
    ["Cost center", configurationCostCenter(v.configuration)],
    [
      "AWS account",
      String(record(v.configuration.account).accountId || "Not selected"),
    ],
    [
      "Region",
      String(record(v.configuration.location).region || "Not selected"),
    ],
    ...baselineSummary(v.configuration),
  ];
  const before = Object.fromEntries(summary(previous));
  const changes = summary(next).filter(([key, value]) => before[key] !== value);
  return changes.length ? (
    <div
      className="wizard-diff"
      role="region"
      aria-label="Configuration changes"
    >
      <table>
        <thead>
          <tr>
            <th>Configuration</th>
            <th>Previous</th>
            <th>Proposed</th>
          </tr>
        </thead>
        <tbody>
          {changes.map(([key, value]) => (
            <tr key={key}>
              <th scope="row">{key}</th>
              <td>{before[key]}</td>
              <td>{value}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  ) : (
    <p>No changes to displayed baseline selections.</p>
  );
}

export function activeCustomerParams(search: string, page: number) {
  return {
    search,
    status: "ACTIVE" as const,
    page,
    pageSize: 50,
    sort: "name,asc" as const,
  };
}

export function EnvironmentEditor({ id }: { id?: string }) {
  const query = useEnvironment(id || "");
  if (id && query.isPending) return <Loading label="Loading environment…" />;
  if (id && query.error) return <ErrorNotice error={query.error} />;
  return (
    <EnvironmentForm
      key={query.data?.environmentId || "new"}
      environment={query.data}
    />
  );
}
// The guided entry has already verified the registered connection and read its inventory.
// Keep one editor for configuration, draft persistence and versioned submission.
export function EnvironmentForm({
  environment,
  guided,
}: {
  environment?: Environment;
  guided?: {
    input: EnvironmentInput;
    customerName: string;
    inventory: AwsDiscovery;
    dedicatedNames: WizardDraft["desiredResources"];
    checkScope: () => Promise<boolean>;
    onSaved: (draft: Environment) => void;
    back: (configuration: EnvironmentInput["configuration"]) => void;
  };
}) {
  const { identity } = useAuth();
  const router = useRouter();
  const cache = useQueryClient();
  const metadata = useMetadata();
  const [input, setInput] = useState<EnvironmentInput>(
    guided?.input ??
      (environment
        ? {
            customerId: environment.customerId,
            cloudProvider: environment.cloudProvider,
            kubernetesDistribution: environment.kubernetesDistribution,
            environmentName: environment.environmentName,
            environmentType: environment.environmentType,
            description: environment.description,
            configurationSchemaVersion: environment.configurationSchemaVersion,
            configuration: environment.configuration,
          }
        : {
            customerId: "",
            cloudProvider: "AWS",
            kubernetesDistribution: "EKS",
            environmentName: "",
            environmentType: "",
            description: "",
            configurationSchemaVersion: "1.0",
            configuration: {},
          }),
  );
  const [initialBootstrapReference] = useState(() =>
    record(record(input.configuration.extensions).bootstrapRequest),
  );
  const updateBootstrapReference = useCallback(
    (reference?: BootstrapRequestReference) => {
      setInput((current) => {
        const extensions = { ...record(current.configuration.extensions) };
        if (reference) extensions.bootstrapRequest = { ...reference };
        else delete extensions.bootstrapRequest;
        const configuration = { ...current.configuration };
        if (Object.keys(extensions).length)
          configuration.extensions = extensions;
        else delete configuration.extensions;
        return { ...current, configuration };
      });
    },
    [],
  );
  const updateDraftIntent = useCallback((draft?: WizardDraft) => {
    setInput((current) => {
      const extensions = { ...record(current.configuration.extensions) };
      if (JSON.stringify(extensions.wizardDraft) === JSON.stringify(draft))
        return current;
      if (draft) extensions.wizardDraft = draft as unknown as JsonValue;
      else delete extensions.wizardDraft;
      const configuration = { ...current.configuration };
      if (Object.keys(extensions).length) configuration.extensions = extensions;
      else delete configuration.extensions;
      return { ...current, configuration };
    });
  }, []);
  const [costCenter, setCostCenter] = useState(
    configurationCostCenter(input.configuration),
  );
  const [search, setSearch] = useState("");
  const [hasDiscovery, setHasDiscovery] = useState(false);
  const [discovery, setDiscovery] = useState<AwsDiscovery | undefined>(
    guided?.inventory,
  );
  const [currentStep, setCurrentStep] = useState(guided ? 1 : 0);
  const reviewing = currentStep === 3;
  const approved = useQuery({
    queryKey: [
      "environment-revision-base",
      environment?.environmentId,
      environment?.approvedVersion,
    ],
    queryFn: () =>
      environments.version(
        environment!.environmentId,
        environment!.approvedVersion!,
      ),
    enabled: reviewing && Boolean(environment?.approvedVersion),
    retry: false,
  });
  const previous = environment?.approvedVersion
    ? approved.data?.environmentId === environment.environmentId &&
      approved.data.customerId === environment.customerId &&
      approved.data.version === environment.approvedVersion
      ? approved.data
      : undefined
    : environment;
  const [guideTarget, setGuideTarget] = useState<HTMLDivElement | null>(null);
  const [actionTarget, setActionTarget] = useState<HTMLDivElement | null>(null);
  const form = useRef<HTMLFormElement>(null);
  const [customerPage, setCustomerPage] = useState(0);
  const customers = useQuery({
    queryKey: ["environment-customers", search, customerPage],
    queryFn: async () =>
      parseResponse(
        customerListSchema,
        (
          await apiClient.get("/customers", {
            params: activeCustomerParams(search, customerPage),
          })
        ).data,
      ),
    enabled: !environment && !guided,
  });
  const [providers, setProviders] = useState<string[]>(
    environment || guided ? [input.cloudProvider] : [],
  );
  const isEks =
    input.cloudProvider === "AWS" && input.kubernetesDistribution === "EKS";
  const schema = useConfigurationSchema(
    input.kubernetesDistribution,
    input.configurationSchemaVersion,
    isEks,
  );
  const canSubmit = !guided || hasPermission(identity, "environment.submit");
  const [savedId, setSavedId] = useState("");
  const attempt = useRef<{ body: string; key: string } | null>(null);
  const mutation = useMutation({
    mutationFn: async ({
      submitAfterSave = false,
      reference,
    }: {
      submitAfterSave?: boolean;
      reference?: BootstrapRequestReference;
    }) => {
      if (
        guided &&
        ((submitAfterSave && !canSubmit) || !(await guided.checkScope()))
      )
        throw new Error(
          "The customer, account or environment type has changed. Return to details and discover resources again.",
        );
      const configuration = { ...input.configuration };
      if (reference)
        configuration.extensions = {
          ...record(configuration.extensions),
          bootstrapRequest: { ...reference },
        };
      if (submitAfterSave) {
        const extensions = { ...record(configuration.extensions) };
        delete extensions.wizardDraft;
        if (Object.keys(extensions).length)
          configuration.extensions = extensions;
        else delete configuration.extensions;
      }
      const clean = {
        ...input,
        configuration: cleanConfiguration(
          configuration,
        ) as EnvironmentInput["configuration"],
      };
      const body = JSON.stringify([
        environment?.environmentId,
        environment?.version,
        clean,
      ]);
      if (attempt.current?.body !== body)
        attempt.current = { body, key: crypto.randomUUID() };
      const options = {
        key: attempt.current!.key,
        version: environment?.version,
      };
      const saved = environment
        ? environments.update(environment.environmentId, clean, options)
        : environments.create(clean, options);
      const draft = await saved;
      if (
        guided &&
        (draft.customerId !== input.customerId ||
          draft.cloudProvider !== input.cloudProvider ||
          draft.environmentName !== input.environmentName ||
          record(draft.configuration.extensions).creationWorkflow !==
            "environment-v2" ||
          (reference &&
            record(record(draft.configuration.extensions).bootstrapRequest)
              .requestId !== reference.requestId) ||
          (environment && draft.environmentId !== environment.environmentId) ||
          !["DRAFT", "REJECTED"].includes(draft.status))
      )
        throw new Error(
          "The saved draft does not match this request. Review the environment directory.",
        );
      if (!submitAfterSave) return draft;
      // The first write may have succeeded even when the submission fails.
      if (guided) {
        setSavedId(draft.environmentId);
        if (!environment)
          cache.setQueryData(["environment", draft.environmentId], draft);
        void cache.invalidateQueries({ queryKey: ["environments"] });
      }
      return environments.action(
        draft.environmentId,
        environment?.status === "REJECTED" ? "resubmit" : "submit",
        {
          version: draft.version,
          comments: "Submitted from environment review.",
        },
        { key: crypto.randomUUID(), version: draft.version },
      );
    },
    onSuccess: async (value, options) => {
      await cache.invalidateQueries({ queryKey: ["environments"] });
      await cache.invalidateQueries({ queryKey: ["environment-count"] });
      if (guided && !options.submitAfterSave) {
        cache.setQueryData(["environment", value.environmentId], value);
        if (options.reference) guided.onSaved(value);
        else
          router.push(
            "/environment-v2?drafts=1&saved=" +
              encodeURIComponent(value.environmentId),
          );
        return;
      }
      await cache.invalidateQueries({
        queryKey: ["environment", value.environmentId],
      });
      router.push(`/environments/${value.environmentId}`);
    },
  });
  const identityComplete = Boolean(
    input.customerId &&
    input.environmentName.trim() &&
    input.environmentType &&
    costCenter.trim() &&
    isEks,
  );
  const canSave = Boolean(
    !mutation.isPending &&
    !savedId &&
    schema.data &&
    metadata.data &&
    input.customerId &&
    input.environmentName.trim() &&
    input.environmentType &&
    providers.length &&
    isEks,
  );
  const invalidateBaseline = (connectionChanged = false) => {
    setHasDiscovery(false);
    if (connectionChanged) setDiscovery(undefined);
    setInput((current) => {
      const configuration = { ...current.configuration };
      // Do not leave references from a changed account or selection on the draft.
      for (const key of [
        "account",
        "location",
        "network",
        "security",
        "iam",
        "encryption",
        "connectivity",
      ])
        if (!guided || !["account", "location"].includes(key))
          delete configuration[key];
      const extensions = { ...record(configuration.extensions) };
      delete extensions.discovery;
      delete extensions.provisioningContract;
      if (Object.keys(extensions).length) configuration.extensions = extensions;
      else delete configuration.extensions;
      return { ...current, configuration };
    });
  };
  const moveTo = (step: number) => {
    if (guided && step === 0) {
      guided.back(input.configuration);
      return;
    }
    setCurrentStep(step);
    requestAnimationFrame(() =>
      document
        .querySelector(".environment-stepper")
        ?.scrollIntoView?.({ block: "start" }),
    );
  };
  const canEdit = identity?.roles.some((r) => r === "CLOUD_ENGINEER");
  if (!canEdit)
    return (
      <ErrorNotice
        error={
          new Error(
            "Only a Cloud Engineer can create or edit an environment. Platform Architects review and approve submitted requests.",
          )
        }
      />
    );
  if (environment && !["DRAFT", "REJECTED"].includes(environment.status))
    return (
      <ErrorNotice
        error={
          new Error("You cannot edit this environment in its current state.")
        }
      />
    );
  if (guided && savedId && mutation.isError)
    return (
      <div className="environment-workspace">
        <PageHeading
          title="Check submission status"
          description="The draft was saved. Open the environment to check its current status before retrying."
        />
        <ErrorNotice error={mutation.error} />
        <Link
          className="button button-primary"
          href={`/environments/${savedId}`}
        >
          Open saved environment
        </Link>
      </div>
    );
  const change = <K extends keyof EnvironmentInput>(
    key: K,
    value: EnvironmentInput[K],
  ) => setInput((v) => ({ ...v, [key]: value }));
  const changeCostCenter = (value: string) => {
    if (hasDiscovery) invalidateBaseline();
    setCostCenter(value);
    setInput((current) => {
      const existingTags = current.configuration.tags;
      const tags =
        existingTags &&
        typeof existingTags === "object" &&
        !Array.isArray(existingTags)
          ? existingTags
          : {};
      return {
        ...current,
        configuration: {
          ...current.configuration,
          tags: { ...tags, CostCenter: value },
        },
      };
    });
  };
  return (
    <div className="environment-workspace environment-form-workspace environment-studio">
      <Link
        className="back-link"
        href={guided ? "/environment-v2" : "/environments"}
      >
        <ArrowLeft size={16} />
        {guided ? "Back to Environment-2.0" : "Back to environments"}
      </Link>
      <PageHeading
        title={
          guided
            ? input.environmentName
            : environment
              ? environment.approvedVersion
                ? `Edit ${environment.environmentName} revision`
                : `Continue ${environment.environmentName} setup`
              : "Create environment"
        }
        description={
          guided
            ? [
                guided.customerName,
                input.environmentType,
                "AWS / EKS",
                guided.inventory.account.accountId,
                guided.inventory.regions[0].region,
              ].join(" · ")
            : environment
              ? "Update the reusable cloud infrastructure baseline. Cluster configuration is managed separately through Cluster Setup requests."
              : "Select the account, confirm the infrastructure baseline, then submit for approval."
        }
      />
      {environment?.approvedVersion && (
        <section
          className="revision-context-banner"
          aria-label="Revision context"
        >
          <span className="revision-context-icon">
            <GitBranch size={20} aria-hidden="true" />
          </span>
          <div>
            <strong>Editing draft revision v{environment.version}</strong>
            <p>
              Approved baseline v{environment.approvedVersion} remains{" "}
              {environment.approvedStatus?.toLowerCase() || "unchanged"} until
              this revision is reviewed and activated.
            </p>
          </div>
          <span className="security-chip">
            <ShieldCheck size={15} aria-hidden="true" />
            Active baseline protected
          </span>
        </section>
      )}
      <ol
        className="environment-stepper"
        aria-label={
          environment
            ? "Environment revision progress"
            : "Environment profile creation progress"
        }
      >
        {[
          { label: "Details & account", step: 0 },
          {
            label: guided ? "Discover resources" : "Account readiness",
            step: 1,
          },
          { label: guided ? "Select resources" : "Infrastructure", step: 2 },
          { label: "Review & submit", step: 3 },
        ].map(({ label, step }, index) => (
          <li
            key={label}
            className={
              step === currentStep
                ? "active current"
                : step < currentStep
                  ? "visited"
                  : ""
            }
            aria-current={step === currentStep ? "step" : undefined}
          >
            <span>
              {step < currentStep ? <CheckCircle2 size={16} /> : index + 1}
            </span>
            {step < currentStep ? (
              <button
                type="button"
                className="wizard-step-link"
                disabled={mutation.isPending}
                onClick={() => moveTo(step)}
              >
                {label}
              </button>
            ) : (
              <strong>{label}</strong>
            )}
          </li>
        ))}
      </ol>
      <div className="environment-creation-layout">
        <form
          ref={form}
          className={`environment-form onboard-wizard onboard-step-${currentStep}`}
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            if (
              reviewing &&
              canSubmit &&
              canSave &&
              identityComplete &&
              hasDiscovery &&
              discovery
            )
              mutation.mutate({ submitAfterSave: true });
          }}
        >
          {!guided && (
            <fieldset
              disabled={mutation.isPending}
              hidden={currentStep !== 0}
              className="panel environment-fieldset"
            >
              <legend className="sr-only">Environment identity</legend>
              <div className="section-heading environment-form-heading">
                <span className="section-number">
                  <Building2 size={19} aria-hidden="true" />
                </span>
                <div>
                  <h2>Environment details</h2>
                </div>
              </div>
              <div className="environment-identity-grid">
                {!environment &&
                  (search ||
                    (customers.data?.pagination.totalPages ?? 0) > 1) && (
                    <label className="field customer-search-field">
                      Filter customers
                      <input
                        value={search}
                        onChange={(e) => {
                          setSearch(e.target.value);
                          setCustomerPage(0);
                        }}
                        placeholder="Search customers by name"
                      />
                    </label>
                  )}
                <label className="field customer-selection-field">
                  Customer *
                  <select
                    required
                    disabled={!!environment}
                    value={input.customerId}
                    onChange={(e) => {
                      const customer = customers.data?.items.find(
                        (c) => c.customerId === e.target.value,
                      );
                      const allowed =
                        customer?.cloudProviders.filter(
                          (p) => p in distributions,
                        ) || [];
                      invalidateBaseline(true);
                      setProviders(allowed);
                      const provider = (
                        allowed.includes("AWS") ? "AWS" : allowed[0] || "AWS"
                      ) as Provider;
                      setInput((v) => ({
                        ...v,
                        customerId: e.target.value,
                        cloudProvider: provider,
                        kubernetesDistribution: distributions[provider],
                        configuration: { tags: { CostCenter: costCenter } },
                      }));
                    }}
                  >
                    <option value="">Select customer</option>
                    {environment ? (
                      <option value={environment.customerId}>
                        {environment.customerName}
                      </option>
                    ) : (
                      customers.data?.items.map((c) => (
                        <option key={c.customerId} value={c.customerId}>
                          {c.name} · {c.status}
                        </option>
                      ))
                    )}
                  </select>
                </label>
                {!environment &&
                  customers.data &&
                  customers.data.pagination.totalPages > 1 && (
                    <div>
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={!customerPage}
                        onClick={() => setCustomerPage((p) => p - 1)}
                      >
                        Previous customers
                      </Button>
                      <Button
                        type="button"
                        variant="secondary"
                        disabled={
                          customerPage + 1 >=
                          customers.data.pagination.totalPages
                        }
                        onClick={() => setCustomerPage((p) => p + 1)}
                      >
                        More customers
                      </Button>
                    </div>
                  )}
                <label className="field">
                  Container distribution *
                  <select
                    disabled={!!environment}
                    value={`${input.cloudProvider}/${input.kubernetesDistribution}`}
                    onChange={(e) => {
                      if (e.target.value !== "AWS/EKS") return;
                      invalidateBaseline(true);
                      setInput((v) => ({
                        ...v,
                        cloudProvider: "AWS",
                        kubernetesDistribution: "EKS",
                        configuration: { tags: { CostCenter: costCenter } },
                      }));
                    }}
                  >
                    {containerPlatformCatalogue.map((category) => (
                      <optgroup key={category.group} label={category.group}>
                        {category.options.map((option) => (
                          <option
                            key={option.value}
                            value={option.value}
                            disabled={
                              !option.supported ||
                              (option.value === "AWS/EKS" &&
                                providers.length > 0 &&
                                !providers.includes("AWS"))
                            }
                          >
                            {option.label}
                            {option.supported
                              ? " · Available"
                              : " · Coming soon"}
                          </option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                </label>
                <label className="field">
                  Environment name *
                  <input
                    required
                    maxLength={150}
                    value={input.environmentName}
                    onChange={(e) => change("environmentName", e.target.value)}
                  />
                </label>
                <label className="field">
                  Environment type *
                  <select
                    required
                    value={input.environmentType}
                    onChange={(e) => {
                      if (hasDiscovery) invalidateBaseline();
                      change("environmentType", e.target.value);
                    }}
                  >
                    <option value="">Select type</option>
                    {metadata.data?.environmentTypes.map((v) => (
                      <option key={v}>{v}</option>
                    ))}
                  </select>
                </label>
                <label className="field">
                  Cost center *
                  <input
                    required
                    maxLength={1024}
                    value={costCenter}
                    onChange={(e) => changeCostCenter(e.target.value)}
                    placeholder="Enter approved billing or project code"
                  />
                </label>
                <label className="field environment-description-field">
                  Description <span className="muted">(optional)</span>
                  <textarea
                    rows={3}
                    maxLength={4000}
                    value={input.description}
                    onChange={(e) => change("description", e.target.value)}
                  />
                </label>
              </div>
            </fieldset>
          )}
          {guided && currentStep === 2 && (
            <div className="panel panel-padding">
              <label className="field">
                Cost center *
                <input
                  required
                  maxLength={1024}
                  value={costCenter}
                  placeholder="Enter approved billing or project code"
                  onChange={(event) => changeCostCenter(event.target.value)}
                />
              </label>
            </div>
          )}
          {guided && schema.error && (
            <ErrorNotice
              error={schema.error}
              onRetry={() => void schema.refetch()}
            />
          )}
          {customers.error && <ErrorNotice error={customers.error} />}{" "}
          {metadata.error && (
            <ErrorNotice
              error={metadata.error}
              onRetry={() => metadata.refetch()}
            />
          )}
          {isEks && identity?.roles.includes("CLOUD_ENGINEER") && (
            <AwsDiscoveryPanel
              key={input.customerId + ":" + input.cloudProvider}
              stage={currentStep}
              identityComplete={identityComplete}
              canReview={canSave}
              onStage={moveTo}
              onInvalidate={invalidateBaseline}
              customerId={input.customerId}
              environmentType={input.environmentType}
              owner={identity.displayName}
              costCenter={costCenter}
              disabled={mutation.isPending}
              actionTarget={actionTarget}
              actorId={identity.subject}
              initialBootstrapReference={initialBootstrapReference}
              initialConfiguration={
                guided?.input.configuration ?? environment?.configuration
              }
              initialInventory={guided?.inventory}
              dedicatedNames={guided?.dedicatedNames}
              environmentName={input.environmentName}
              onDraftIntent={updateDraftIntent}
              onTrackRequest={updateBootstrapReference}
              onCreated={
                guided
                  ? (reference) => {
                      updateBootstrapReference(reference);
                      mutation.mutate({ reference });
                    }
                  : undefined
              }
              guideTarget={guideTarget}
              allowLegacy={Boolean(environment) && !guided}
              onApply={(configuration) => {
                setHasDiscovery(true);
                setInput((current) => ({
                  ...current,
                  configuration: {
                    ...current.configuration,
                    ...configuration,
                    tags: {
                      ...record(current.configuration.tags),
                      ...record(configuration.tags),
                    },
                    extensions: {
                      ...record(current.configuration.extensions),
                      ...record(configuration.extensions),
                    },
                  },
                }));
              }}
              onDiscovered={setDiscovery}
            />
          )}
          {!isEks && currentStep === 0 && (
            <section className="panel panel-padding environment-config">
              <h2>Container distribution not yet available</h2>
              <p className="muted">
                Navigan currently provisions AWS EKS environments. The selected
                container platform will receive its own discovery, bootstrap,
                environment configuration, and provisioning workflow in a future
                release.
              </p>
              <span className="security-chip needs-review">Coming soon</span>
            </section>
          )}
          {mutation.error && <ErrorNotice error={mutation.error} />}{" "}
          {mutation.error instanceof ApiError &&
            Array.isArray(mutation.error.details?.fields) && (
              <ul className="notice notice-error">
                {(
                  mutation.error.details.fields as {
                    field?: string;
                    message?: string;
                  }[]
                ).map((v, i) => (
                  <li key={i}>
                    {v.field}: {v.message}
                  </li>
                ))}
              </ul>
            )}
          {reviewing && (
            <section
              className="panel panel-padding environment-review-panel wizard-review"
              aria-label="Review environment before submission"
            >
              <div className="section-heading">
                <Eye size={20} />
                <div>
                  <h2>Confirm the environment baseline</h2>
                  <p className="muted">
                    Review the selections before requesting Platform Architect
                    approval.
                  </p>
                </div>
              </div>
              <div className="wizard-review-section">
                <div className="wizard-review-title">
                  <h3>Environment &amp; account</h3>
                  <button
                    type="button"
                    className="wizard-step-link"
                    onClick={() => moveTo(0)}
                  >
                    Edit details
                  </button>
                </div>
                <dl className="details-grid">
                  <div>
                    <dt>Customer</dt>
                    <dd>
                      {guided?.customerName ||
                        environment?.customerName ||
                        customers.data?.items.find(
                          (c) => c.customerId === input.customerId,
                        )?.name ||
                        input.customerId}
                    </dd>
                  </div>
                  <div>
                    <dt>Environment</dt>
                    <dd>
                      {input.environmentName} · {input.environmentType}
                    </dd>
                  </div>
                  <div>
                    <dt>Distribution</dt>
                    <dd>
                      <ProviderBadges codes={[input.cloudProvider]} compact /> /{" "}
                      {input.kubernetesDistribution}
                    </dd>
                  </div>
                  <div>
                    <dt>Cost center</dt>
                    <dd>{costCenter}</dd>
                  </div>
                  <div>
                    <dt>AWS account</dt>
                    <dd>
                      {String(
                        record(input.configuration.account).accountId ||
                          "Not selected",
                      )}
                    </dd>
                  </div>
                  <div>
                    <dt>Region</dt>
                    <dd>
                      {String(
                        record(input.configuration.location).region ||
                          "Not selected",
                      )}
                    </dd>
                  </div>
                </dl>
              </div>
              <div className="wizard-review-section">
                <div className="wizard-review-title">
                  <h3>Infrastructure</h3>
                  <button
                    type="button"
                    className="wizard-step-link"
                    onClick={() => moveTo(2)}
                  >
                    Edit infrastructure
                  </button>
                </div>
                <dl className="details-grid">
                  {baselineSummary(input.configuration).map(
                    ([label, value]) => (
                      <div key={label}>
                        <dt>{label}</dt>
                        <dd>{value}</dd>
                      </div>
                    ),
                  )}
                </dl>
              </div>
              {environment && (
                <div className="wizard-review-section">
                  <h3>
                    {environment.approvedVersion
                      ? `Changes from approved baseline v${environment.approvedVersion}`
                      : "Changes from saved draft"}
                  </h3>
                  {approved.isFetching ? (
                    <p>Checking previous approved revision…</p>
                  ) : previous ? (
                    <RevisionDiff previous={previous} next={input} />
                  ) : (
                    <p role="status">
                      Approved revision comparison unavailable. Review the exact
                      proposed configuration.
                    </p>
                  )}
                </div>
              )}
              <details className="onboarding-finding-group">
                <summary>Readiness and installation evidence</summary>
                <p>
                  Inventory fetched {discovery?.fetchedAt}. Live identity,
                  capacity, endpoint policies, registry and GitOps access remain
                  separate provisioning checks.
                </p>
                <button
                  type="button"
                  className="wizard-step-link"
                  onClick={() => moveTo(1)}
                >
                  Review readiness
                </button>
              </details>
              <p className="notice">
                Submitting requests Platform Architect review only. No Terraform
                apply or infrastructure change starts here.
              </p>
            </section>
          )}
          <div
            className="environment-actions environment-save-bar"
            data-guided={guided ? "true" : undefined}
          >
            {guided && currentStep === 1 ? (
              <div className="env-v2-footer">
                <div
                  ref={setGuideTarget}
                  aria-live="polite"
                  aria-atomic="true"
                />
                {mutation.variables?.reference &&
                  (mutation.isError ? (
                    <span role="alert">
                      Request sent. Draft save failed. Keep the request ID and
                      retry Save draft &amp; exit.
                    </span>
                  ) : mutation.isSuccess ? (
                    <span className="muted">Draft saved with this request</span>
                  ) : null)}
              </div>
            ) : guided ? (
              <div className="env-v2-footer" aria-live="polite">
                <div className="env-v2-guide">
                  <div>
                    <span>
                      <CheckCircle2 size={14} aria-hidden="true" />
                      {reviewing ? "Resources selected" : "AWS checked"}
                    </span>
                    <span aria-hidden="true">›</span>
                    <strong>
                      {reviewing
                        ? "4 of 4 · Review and submit"
                        : "3 of 4 · Select resources"}
                    </strong>
                  </div>
                  <p>
                    <b>Next</b> ·{" "}
                    {reviewing
                      ? "Confirm your choices and submit for Platform Architect approval. Submission creates no resources."
                      : "Choose your network, roles and key, then review the environment."}
                  </p>
                </div>
              </div>
            ) : (
              <div>
                <strong>
                  {reviewing
                    ? "Ready to submit"
                    : currentStep === 0
                      ? "Complete required details"
                      : currentStep === 1
                        ? "Review account readiness"
                        : "Select and verify infrastructure"}
                </strong>
                <p className="muted">
                  {reviewing
                    ? "Platform Architect approval required. No provisioning starts on submission."
                    : "Save and resume later without submitting."}
                </p>
              </div>
            )}
            <div className="environment-save-buttons">
              {currentStep > 0 && (
                <Button
                  type="button"
                  variant="secondary"
                  disabled={mutation.isPending}
                  onClick={() => moveTo(currentStep - 1)}
                >
                  <ArrowLeft size={17} />{" "}
                  {guided
                    ? [
                        "",
                        "Environment details",
                        "Discover resources",
                        "Select resources",
                      ][currentStep]
                    : "Back"}
                </Button>
              )}
              <Button
                type="button"
                variant="secondary"
                disabled={!canSave}
                onClick={() => mutation.mutate({ submitAfterSave: false })}
              >
                <Save size={17} />
                {mutation.isPending
                  ? "Saving…"
                  : environment && !guided
                    ? "Save revision & exit"
                    : "Save draft & exit"}
              </Button>
              <div
                ref={setActionTarget}
                className="environment-primary-action"
              />
              {reviewing && (
                <Button
                  type="submit"
                  disabled={
                    !canSubmit ||
                    !canSave ||
                    !identityComplete ||
                    !hasDiscovery ||
                    !discovery
                  }
                >
                  <Send size={17} />
                  {mutation.isPending
                    ? "Submitting…"
                    : !canSubmit
                      ? "Submission permission required"
                      : environment?.status === "REJECTED" && guided
                        ? "Resubmit for approval"
                        : "Submit for approval"}
                </Button>
              )}
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
