import Link from "next/link";
import type { ReactNode } from "react";

export default function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-slate-50 px-4 py-12">
      <Link href="/" className="mb-6 flex items-center gap-2.5">
        <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-slate-900 text-sm font-bold text-white">
          FP
        </div>
        <span className="text-lg font-semibold tracking-tight text-slate-900">FinPilot AI</span>
      </Link>
      <div className="w-full max-w-md">{children}</div>
    </div>
  );
}
