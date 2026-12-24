"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiFetch, type AuthSessionResponse } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const loginSchema = z.object({
  email: z.string().email("Enter a valid work email address."),
  password: z.string().min(1, "Password is required."),
});

type LoginValues = z.infer<typeof loginSchema>;

export default function LoginPage() {
  const router = useRouter();
  const { applyAuthSession } = useAuth();
  const {
    register,
    handleSubmit,
    getValues,
    formState: { errors },
  } = useForm<LoginValues>({
    resolver: zodResolver(loginSchema),
  });

  const loginMutation = useMutation({
    mutationFn: (values: LoginValues) =>
      apiFetch<AuthSessionResponse>("/api/v1/auth/login", {
        method: "POST",
        body: values,
      }),
    onSuccess: (session) => {
      applyAuthSession(session);
      if (session.organizations.length === 0) {
        router.push("/onboarding/organization");
      } else {
        router.push("/dashboard");
      }
    },
  });

  const resendMutation = useMutation({
    mutationFn: (email: string) =>
      apiFetch<{ message: string }>("/api/v1/auth/resend-verification", {
        method: "POST",
        body: {
          email,
          redirect_to:
            typeof window !== "undefined" ? `${window.location.origin}/verify-email` : undefined,
        },
      }),
  });

  const errorMessage =
    loginMutation.error instanceof ApiError
      ? loginMutation.error.message
      : loginMutation.error?.message;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Sign in to FinPilot AI</CardTitle>
        <CardDescription>Access your organization ledgers, approvals, and filings.</CardDescription>
      </CardHeader>
      <CardContent>
        <form
          onSubmit={handleSubmit((values) => loginMutation.mutate(values))}
          className="space-y-4"
        >
          <div className="space-y-1.5">
            <Label htmlFor="email">Email</Label>
            <Input id="email" type="email" placeholder="cfo@company.com" {...register("email")} />
            {errors.email && <p className="text-xs text-red-600">{errors.email.message}</p>}
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <Label htmlFor="password">Password</Label>
              <Link href="/forgot-password" className="text-xs text-slate-600 hover:text-slate-900">
                Forgot password?
              </Link>
            </div>
            <Input id="password" type="password" {...register("password")} />
            {errors.password && <p className="text-xs text-red-600">{errors.password.message}</p>}
          </div>

          {errorMessage && (
            <div className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-700">
              <p>{errorMessage}</p>
              {errorMessage.toLowerCase().includes("confirm") && (
                <button
                  type="button"
                  onClick={() => resendMutation.mutate(getValues("email"))}
                  className="mt-1 font-medium underline"
                >
                  Resend verification email
                </button>
              )}
            </div>
          )}

          {resendMutation.isSuccess && (
            <p className="rounded-md border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
              {resendMutation.data.message}
            </p>
          )}

          <Button type="submit" className="w-full" disabled={loginMutation.isPending}>
            {loginMutation.isPending ? "Signing in..." : "Sign In"}
          </Button>
        </form>

        <p className="mt-4 text-center text-xs text-slate-600">
          New to FinPilot AI?{" "}
          <Link href="/register" className="font-medium text-slate-900 underline">
            Create an account
          </Link>
        </p>
      </CardContent>
    </Card>
  );
}
