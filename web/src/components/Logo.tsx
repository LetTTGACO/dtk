export interface LogoProps {
  size?: number
  className?: string
}

export function Logo({ size = 24, className }: LogoProps) {
  return (
    <img
      src="/favicon.svg?v=2"
      width={size}
      height={size}
      className={className}
      alt=""
      aria-hidden="true"
    />
  )
}
