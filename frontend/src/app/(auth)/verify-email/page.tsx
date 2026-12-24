"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  ApiError,
  apiFetch,
  type AuthSessionResponse,
  type RegisterResponse,
} from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const verifySchema = z.object({
  token_hash: z.string().min(6, "Verification token is required."),
});

type VerifyValues = z.infer<typeof verifySchema>;

export default function VerifyEmailPage() {
  const router = useRouter();
  const { applyAuthSession } = useAuth();
  const {
    register,
    handleSubmit,
    setValue,
    formState: { errors },
  } = useForm<VerifyValues>({
    resolver: zodResolver(verifySchema),
  });

  const verifyMutation = useMutation({
    mutationFn: (values: VerifyValues) =>
      apiFetch<AuthSessionResponse | RegisterResponse>("/api/v1/auth/verify-email", {
        method: "POST",
        body: { token_hash: values.token_hash, type: "signup" },
      }),
    onSuccess: (res) => {
      if ("access_token" in res && res.access_token && "organizations" in res) {
        applyAuthSession(res as AuthSessionResponse);
        router.push("/onboarding/organization");
      }
    },
  });

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const tokenHash = params.get("token_hash");
    if (tokenHash) {
      setValue("token_hash", tokenHash);
    }
  }, [setValue]);

  const errorMessage =
    verifyMutation.error instanceof ApiError
      ? verifyMutation.error.message
      : verifyMutation.error?.message;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Verify your email</CardTitle>
        <CardDescription>
          Confirm your Supabase email verification token to continue.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form
          onSubmit={handleSubmit((values) => verifyMutation.mutate(values))}
          className="space-y-4"
        >
          <div className="space-y-1.5">
            <Label htmlFor="token_hash">Verification Token</Label>
            <Input id="token_hash" placeholder="Paste token_hash" {...register("token_hash")} />
            {errors.token_hash && (
              <p className="text-xs text-red-600">{errors.token_hash.message}</p>
            )}
          </div>

          {errorMessage && (
            <p className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-700">
              {errorMessage}
            </p>
          )}

          {verifyMutation.isSuccess && (
            <p className="rounded-md border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
              Email verified!{" "}
              <Link href="/login" className="font-medium underline">
                Proceed to Sign In
              </Link>
            </p>
          )}

          <Button type="submit" className="w-full" disabled={verifyMutation.isPending}>
            {verifyMutation.isPending ? "Verifying..." : "Verify Email"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
