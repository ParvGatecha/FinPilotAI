-- FinPilot AI Supabase Storage Bucket & Tenant Isolation Policies
-- Run once in the Supabase SQL Editor after creating your project.

INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
VALUES (
    'finpilot-documents',
    'finpilot-documents',
    FALSE,
    20971520, -- 20 MB per object (within Supabase free-tier 50 MB upload cap)
    ARRAY[
        'application/pdf',
        'image/png',
        'image/jpeg',
        'image/webp',
        'image/tiff'
    ]
)
ON CONFLICT (id) DO UPDATE SET
    public = FALSE,
    file_size_limit = EXCLUDED.file_size_limit,
    allowed_mime_types = EXCLUDED.allowed_mime_types;

-- Ensure public anonymous access is strictly denied; all browser uploads/downloads
-- route through FinPilot backend RBAC APIs using the server-side service role.
DROP POLICY IF EXISTS "finpilot_deny_public_anon" ON storage.objects;
CREATE POLICY "finpilot_deny_public_anon"
ON storage.objects
FOR ALL
TO anon
USING (bucket_id <> 'finpilot-documents')
WITH CHECK (bucket_id <> 'finpilot-documents');

-- Optional authenticated direct-storage safety policy scoped to active organization membership:
-- Object keys follow `<organization_id>/<document_id>_<filename>` or `work_order_photos/<organization_id>/...`.
DROP POLICY IF EXISTS "finpilot_org_scoped_read" ON storage.objects;
CREATE POLICY "finpilot_org_scoped_read"
ON storage.objects
FOR SELECT
TO authenticated
USING (
    bucket_id = 'finpilot-documents'
    AND EXISTS (
        SELECT 1
        FROM organization_members om
        JOIN user_profiles up ON up.id = om.user_id
        WHERE up.supabase_user_id = auth.uid()
          AND om.is_active = TRUE
          AND (
              (storage.foldername(name))[1] = om.organization_id::text
              OR (
                  (storage.foldername(name))[1] = 'work_order_photos'
                  AND (storage.foldername(name))[2] = om.organization_id::text
              )
          )
    )
);
