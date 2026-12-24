CREATE TABLE "floor_plans" (
    "id" TEXT NOT NULL,
    "token" TEXT NOT NULL,
    "title" TEXT NOT NULL,
    "clientName" TEXT,
    "files" JSONB NOT NULL,
    "layout" JSONB NOT NULL,
    "published" BOOLEAN NOT NULL DEFAULT false,
    "createdById" TEXT,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,
    "updatedAt" TIMESTAMP(3) NOT NULL,
    CONSTRAINT "floor_plans_pkey" PRIMARY KEY ("id")
);
CREATE UNIQUE INDEX "floor_plans_token_key" ON "floor_plans"("token");
CREATE INDEX "floor_plans_createdAt_idx" ON "floor_plans"("createdAt");
