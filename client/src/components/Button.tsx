import type { ButtonHTMLAttributes, ReactNode } from "react";

import styles from "./Button.module.css";

export type ButtonVariant = "primary" | "secondary" | "quiet" | "danger";

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: "default" | "small";
  icon?: ReactNode;
  /**
   * Why this control cannot be pressed. Rendered as visible text beside the button —
   * never a tooltip, and never a 403 the user has to click into to discover.
   */
  disabledReason?: string;
}

export function Button({
  variant = "secondary",
  size = "default",
  icon,
  disabledReason,
  disabled,
  children,
  className,
  ...rest
}: ButtonProps) {
  const isDisabled = disabled || Boolean(disabledReason);
  const classes = [
    styles.button,
    styles[variant],
    size === "small" ? styles.small : "",
    className ?? "",
  ]
    .filter(Boolean)
    .join(" ");

  const button = (
    <button type="button" className={classes} disabled={isDisabled} {...rest}>
      {icon ? <span className={styles.icon}>{icon}</span> : null}
      {children}
    </button>
  );

  if (!disabledReason) return button;

  return (
    <span className={styles.wrap}>
      {button}
      <span className={styles.reason}>{disabledReason}</span>
    </span>
  );
}
