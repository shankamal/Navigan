"use client";

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { ArrowLeft, ArrowRight, Check } from "lucide-react";
import { migrationWorkflowSteps } from "./migration-workflow";
import css from "./migration-navigation.module.css";

export const reviewSteps = [
  "Scope & target",
  "Admission",
  "Workload staging",
  "Runtime evidence",
] as const;
type Props = {
  name: string;
  customer?: string;
  active: number;
  labels?: readonly string[];
  completed?: readonly number[];
  available?: readonly number[];
  select?: (stage: number) => void;
};

// The shell keeps ownership of the menu, resize handle and mobile drawer.
// Mount only for migration details. Removing this portal restores the menu.
export function MigrationNavigation({
  name,
  customer,
  active,
  labels = migrationWorkflowSteps,
  completed = [],
  available = [],
  select,
}: Props) {
  const [slot, setSlot] = useState<Element | null>(null);
  const [global, setGlobal] = useState(false);
  useEffect(() => {
    setSlot(document.querySelector("#platform-navigation .sidebar-navigation"));
  }, []);
  const content = (
    <div className={css.navigation} data-local={!global} data-inline={!slot}>
      {slot && (
        <button
          className={css.switcher}
          type="button"
          onClick={() => setGlobal(!global)}
          title={global ? "Back to migration" : "Back to Navigan"}
          aria-label={global ? "Back to migration" : "Back to Navigan"}
        >
          {global ? <ArrowRight size={16} /> : <ArrowLeft size={16} />}
          <span>{global ? "Back to migration" : "Back to Navigan"}</span>
        </button>
      )}
      {!global && (
        <nav aria-label="Migration workspace">
          <div className={css.context}>
            <small>Migration workspace</small>
            <strong>{name}</strong>
            {customer && <span>{customer}</span>}
          </div>
          <ol aria-label="Migration workflow">
            {labels.map((label, index) => {
              const step = index + 1;
              const done = completed.includes(step) && step !== active;
              return (
                <li
                  key={label}
                  aria-current={active === step ? "step" : undefined}
                >
                  <button
                    type="button"
                    disabled={!select || !available.includes(step)}
                    onClick={() => select?.(step)}
                    title={label}
                    aria-label={label}
                  >
                    <span className={css.marker} data-done={done}>
                      {done ? <Check size={13} aria-label="Completed" /> : step}
                    </span>
                    <span>{label}</span>
                  </button>
                </li>
              );
            })}
          </ol>
        </nav>
      )}
    </div>
  );
  return slot ? createPortal(content, slot) : content;
}

export function ViewTabs<T extends string>({
  label,
  items,
  active,
  onChange,
  locked = false,
}: {
  label: string;
  items: readonly (readonly [T, React.ReactNode, boolean?])[];
  active: T;
  onChange: (view: T) => void;
  locked?: boolean;
}) {
  return (
    <nav aria-label={label} className={css.tabs}>
      {items.map(([id, title, disabled]) => (
        <button
          key={id}
          type="button"
          aria-pressed={id === active}
          disabled={locked || disabled}
          onClick={() => onChange(id)}
        >
          {title}
        </button>
      ))}
    </nav>
  );
}
