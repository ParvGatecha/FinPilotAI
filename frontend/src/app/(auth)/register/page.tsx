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
import { ApiError, apiFetch, type RegisterResponse } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const registerSchema = z
  .object({
    full_name: z.string().min(2, "Full name must be at least 2 characters."),
    email: z.string().email("Enter a valid email address."),
    password: z.string().min(8, "Password must be at least 8 characters."),
    confirm_password: z.string().min(8, "Confirm your password."),
  })
  .refine((data) => data.password === data.confirm_password, {
    message: "Passwords do not match.",
    path: ["confirm_password"],
  });

type RegisterValues = z.infer<typeof registerSchema>;

export default function RegisterPage() {
  const router = useRouter();
  const { applyAuthSession } = useAuth();
  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<RegisterValues>({
    resolver: zodResolver(registerSchema),
  });

  const registerMutation = useMutation({
    mutationFn: (values: RegisterValues) =>
      apiFetch<RegisterResponse>("/api/v1/auth/register", {
        method: "POST",
        body: {
          full_name: values.full_name,
          email: values.email,
          password: values.password,
          redirect_to:
            typeof window !== "undefined" ? `${window.location.origin}/verify-email` : undefined,
        },
      }),
    onSuccess: (res) => {
      if (!res.requires_email_verification && res.access_token) {
        applyAuthSession({
          access_token: res.access_token,
          refresh_token: res.refresh_token,
          token_type: "bearer",
          expires_in: null,
          user: res.user,
          organizations: [],
        });
        router.push("/onboarding/organization");
      }
    },
  });

  const errorMessage =
    registerMutation.error instanceof ApiError
      ? registerMutation.error.message
      : registerMutation.error?.message;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Create your FinPilot AI account</CardTitle>
        <CardDescription>
          Register via Supabase Auth to onboard your organization and finance team.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {registerMutation.isSuccess && registerMutation.data.requires_email_verification ? (
          <div className="space-y-4 text-sm">
            <div className="rounded-md border border-emerald-200 bg-emerald-50 p-4 text-emerald-800">
              <p className="font-medium">Verification email sent</p>
              <p className="mt-1 text-xs">{registerMutation.data.message}</p>
            </div>
            <Link href="/verify-email" className="block">
              <Button variant="outline" className="w-full">
                Enter verification token
              </Button>
            </Link>
            <Link href="/login" className="block">
              <Button className="w-full">Return to Sign In</Button>
            </Link>
          </div>
        ) : (
          <form
            onSubmit={handleSubmit((values) => registerMutation.mutate(values))}
            className="space-y-4"
          >
            <div className="space-y-1.5">
              <Label htmlFor="full_name">Full Name</Label>
              <Input id="full_name" placeholder="Aarav Mehta" {...register("full_name")} />
              {errors.full_name && (
                <p className="text-xs text-red-600">{errors.full_name.message}</p>
              )}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="email">Work Email</Label>
              <Input
                id="email"
                type="email"
                placeholder="aarav@company.com"
                {...register("email")}
              />
              {errors.email && <p className="text-xs text-red-600">{errors.email.message}</p>}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="password">Password</Label>
              <Input id="password" type="password" {...register("password")} />
              {errors.password && <p className="text-xs text-red-600">{errors.password.message}</p>}
            </div>

            <div className="space-y-1.5">
              <Label htmlFor="confirm_password">Confirm Password</Label>
              <Input id="confirm_password" type="password" {...register("confirm_password")} />
              {errors.confirm_password && (
                <p className="text-xs text-red-600">{errors.confirm_password.message}</p>
              )}
            </div>

            {errorMessage && (
              <p className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-700">
                {errorMessage}
              </p>
            )}

            <Button type="submit" className="w-full" disabled={registerMutation.isPending}>
              {registerMutation.isPending ? "Creating account..." : "Create Account"}
            </Button>
          </form>
        )}

        <p className="mt-4 text-center text-xs text-slate-600">
          Already have an account?{" "}
          <Link href="/login" className="font-medium text-slate-900 underline">
            Sign in
          </Link>
        </p>
      </CardContent>
    </Card>
  );
}
