"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiFetch } from "@/lib/api-client";

const forgotSchema = z.object({
  email: z.string().email("Enter a valid email address."),
});

type ForgotValues = z.infer<typeof forgotSchema>;

export default function ForgotPasswordPage() {
  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<ForgotValues>({
    resolver: zodResolver(forgotSchema),
  });

  const forgotMutation = useMutation({
    mutationFn: (values: ForgotValues) =>
      apiFetch<{ message: string }>("/api/v1/auth/forgot-password", {
        method: "POST",
        body: {
          email: values.email,
          redirect_to:
            typeof window !== "undefined" ? `${window.location.origin}/reset-password` : undefined,
        },
      }),
  });

  const errorMessage =
    forgotMutation.error instanceof ApiError
      ? forgotMutation.error.message
      : forgotMutation.error?.message;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Reset your password</CardTitle>
        <CardDescription>
          We will send a password recovery link to your registered email address.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form
          onSubmit={handleSubmit((values) => forgotMutation.mutate(values))}
          className="space-y-4"
        >
          <div className="space-y-1.5">
            <Label htmlFor="email">Email</Label>
            <Input id="email" type="email" placeholder="you@company.com" {...register("email")} />
            {errors.email && <p className="text-xs text-red-600">{errors.email.message}</p>}
          </div>

          {errorMessage && (
            <p className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-700">
              {errorMessage}
            </p>
          )}

          {forgotMutation.isSuccess && (
            <p className="rounded-md border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
              {forgotMutation.data.message}
            </p>
          )}

          <Button type="submit" className="w-full" disabled={forgotMutation.isPending}>
            {forgotMutation.isPending ? "Sending recovery link..." : "Send Recovery Link"}
          </Button>
        </form>

        <p className="mt-4 text-center text-xs text-slate-600">
          Remembered your password?{" "}
          <Link href="/login" className="font-medium text-slate-900 underline">
            Back to Sign In
          </Link>
        </p>
      </CardContent>
    </Card>
  );
}
