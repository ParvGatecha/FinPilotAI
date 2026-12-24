"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiFetch } from "@/lib/api-client";

const resetSchema = z
  .object({
    access_token: z.string().min(10, "Recovery token is required."),
    new_password: z.string().min(8, "Password must be at least 8 characters."),
    confirm_password: z.string().min(8),
  })
  .refine((data) => data.new_password === data.confirm_password, {
    message: "Passwords do not match.",
    path: ["confirm_password"],
  });

type ResetValues = z.infer<typeof resetSchema>;

export default function ResetPasswordPage() {
  const {
    register,
    handleSubmit,
    setValue,
    formState: { errors },
  } = useForm<ResetValues>({
    resolver: zodResolver(resetSchema),
  });

  useEffect(() => {
    const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    const accessToken = hashParams.get("access_token");
    if (accessToken) {
      setValue("access_token", accessToken);
    }
  }, [setValue]);

  const resetMutation = useMutation({
    mutationFn: (values: ResetValues) =>
      apiFetch<{ message: string }>("/api/v1/auth/reset-password", {
        method: "POST",
        body: {
          access_token: values.access_token,
          new_password: values.new_password,
        },
      }),
  });

  const errorMessage =
    resetMutation.error instanceof ApiError
      ? resetMutation.error.message
      : resetMutation.error?.message;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Set a new password</CardTitle>
        <CardDescription>
          Complete your password recovery using the token from your email link.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form
          onSubmit={handleSubmit((values) => resetMutation.mutate(values))}
          className="space-y-4"
        >
          <div className="space-y-1.5">
            <Label htmlFor="access_token">Recovery Token</Label>
            <Input
              id="access_token"
              placeholder="Paste recovery token"
              {...register("access_token")}
            />
            {errors.access_token && (
              <p className="text-xs text-red-600">{errors.access_token.message}</p>
            )}
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="new_password">New Password</Label>
            <Input id="new_password" type="password" {...register("new_password")} />
            {errors.new_password && (
              <p className="text-xs text-red-600">{errors.new_password.message}</p>
            )}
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

          {resetMutation.isSuccess && (
            <div className="rounded-md border border-emerald-200 bg-emerald-50 p-3 text-xs text-emerald-700">
              {resetMutation.data.message}{" "}
              <Link href="/login" className="font-medium underline">
                Sign in now
              </Link>
            </div>
          )}

          <Button type="submit" className="w-full" disabled={resetMutation.isPending}>
            {resetMutation.isPending ? "Updating..." : "Update Password"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
