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
import { ApiError, apiFetch } from "@/lib/api-client";
import { useAuth } from "@/lib/auth-store";

const acceptSchema = z.object({
  token: z.string().min(16, "Enter the invitation token."),
});

type AcceptValues = z.infer<typeof acceptSchema>;

export default function AcceptInvitationPage() {
  const router = useRouter();
  const { accessToken, refreshMe, setActiveOrganizationId } = useAuth();
  const {
    register,
    handleSubmit,
    setValue,
    formState: { errors },
  } = useForm<AcceptValues>({
    resolver: zodResolver(acceptSchema),
  });

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const token = params.get("token");
    if (token) setValue("token", token);
  }, [setValue]);

  const acceptMutation = useMutation({
    mutationFn: (values: AcceptValues) =>
      apiFetch<{
        organization_id: string;
        organization_name: string;
        role: string;
        message: string;
      }>("/api/v1/users/invitations/accept", {
        method: "POST",
        token: accessToken,
        body: values,
      }),
    onSuccess: async (res) => {
      await refreshMe();
      setActiveOrganizationId(res.organization_id);
      router.push("/dashboard");
    },
  });

  if (!accessToken) {
    return (
      <Card className="max-w-lg">
        <CardHeader>
          <CardTitle>Sign in to accept invitation</CardTitle>
          <CardDescription>
            Sign in with the email address that received the organization invitation.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Link href="/login">
            <Button>Go to Sign In</Button>
          </Link>
        </CardContent>
      </Card>
    );
  }

  const errorMessage =
    acceptMutation.error instanceof ApiError
      ? acceptMutation.error.message
      : acceptMutation.error?.message;

  return (
    <Card className="mx-auto max-w-lg">
      <CardHeader>
        <CardTitle>Accept Organization Invitation</CardTitle>
        <CardDescription>
          Paste your invitation token to join the organization with your assigned RBAC role.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form
          onSubmit={handleSubmit((values) => acceptMutation.mutate(values))}
          className="space-y-4"
        >
          <div className="space-y-1.5">
            <Label htmlFor="token">Invitation Token</Label>
            <Input id="token" placeholder="Paste invitation token" {...register("token")} />
            {errors.token && <p className="text-xs text-red-600">{errors.token.message}</p>}
          </div>

          {errorMessage && (
            <p className="rounded-md border border-red-200 bg-red-50 p-3 text-xs text-red-700">
              {errorMessage}
            </p>
          )}

          <Button type="submit" className="w-full" disabled={acceptMutation.isPending}>
            {acceptMutation.isPending ? "Joining organization..." : "Accept Invitation"}
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
