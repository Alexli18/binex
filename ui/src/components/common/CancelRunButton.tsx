/** "Cancel run" inside a modal: pushed to the left, away from the answer buttons. */
export function CancelRunButton({ onClick, cancelling }: { onClick: () => void; cancelling?: boolean }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={cancelling}
      className="mr-auto px-4 py-2 text-sm text-red-400 hover:text-red-300 disabled:opacity-50"
    >
      {cancelling ? 'Cancelling...' : 'Cancel run'}
    </button>
  );
}
