import { useState, type InputHTMLAttributes } from 'react'
import { Eye } from 'lucide-react'

type PasswordFieldProps = Omit<InputHTMLAttributes<HTMLInputElement>, 'type'>

// Reveals the password only while the eye button is actively pressed - released (mouse up,
// mouse leaving the button, or touch end/cancel) hides it immediately, never on a toggled click.
export function PasswordField({ className, disabled, ...props }: PasswordFieldProps): JSX.Element {
  const [revealed, setRevealed] = useState(false)

  const show = (): void => {
    if (!disabled) setRevealed(true)
  }
  const hide = (): void => setRevealed(false)

  return (
    <div className="relative">
      <input
        {...props}
        disabled={disabled}
        type={revealed ? 'text' : 'password'}
        className={`w-full pr-10 ${className ?? ''}`}
      />
      <button
        type="button"
        disabled={disabled}
        aria-label="Show password"
        tabIndex={-1}
        onMouseDown={show}
        onMouseUp={hide}
        onMouseLeave={hide}
        onTouchStart={show}
        onTouchEnd={hide}
        onTouchCancel={hide}
        className="absolute right-2 top-1/2 -translate-y-1/2 rounded-full p-1.5 text-ink-500 hover:text-ink-700 disabled:opacity-30"
      >
        <Eye size={16} />
      </button>
    </div>
  )
}
