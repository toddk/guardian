import { useId, useLayoutEffect, useRef, type ReactNode } from "react";

type Props = {
  title: string;
  close: () => void;
  children: ReactNode;
  actions?: ReactNode;
  className?: string;
};

export function Modal({ title, close, children, actions, className = "" }: Props) {
  const dialog = useRef<HTMLDialogElement>(null);
  const heading = useId();
  useLayoutEffect(() => {
    const element = dialog.current!;
    const trigger = document.activeElement;
    element.showModal();
    element.querySelector<HTMLButtonElement>("[data-close]")?.focus({ preventScroll: true });
    return () => {
      element.close();
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true });
    };
  }, []);

  return <dialog ref={dialog} className={"modal " + className} aria-labelledby={heading}
    onCancel={event => { event.preventDefault(); close(); }}
    onClick={event => { if (event.target === event.currentTarget) close(); }}>
    <div className="modal-content">
      <div className="row modal-bar">
        <h2 id={heading}>{title}</h2>
        <div className="row">
          {actions}
          <button data-close aria-label={"Close " + title.toLowerCase()} onClick={close}>Close</button>
        </div>
      </div>
      {children}
    </div>
  </dialog>;
}
