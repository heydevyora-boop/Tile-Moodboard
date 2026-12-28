
-- CreateTable
CREATE TABLE "ai_usage" (
    "id" TEXT NOT NULL,
    "feature" TEXT NOT NULL,
    "detail" TEXT,
    "model" TEXT NOT NULL,
    "inputTokens" INTEGER NOT NULL DEFAULT 0,
    "outputTokens" INTEGER NOT NULL DEFAULT 0,
    "images" INTEGER NOT NULL DEFAULT 0,
    "costInr" DECIMAL(12,4) NOT NULL,
    "estimated" BOOLEAN NOT NULL DEFAULT false,
    "userId" TEXT,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "ai_usage_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "ai_instructions" (
    "key" TEXT NOT NULL,
    "text" TEXT NOT NULL,
    "updatedAt" TIMESTAMP(3) NOT NULL,

    CONSTRAINT "ai_instructions_pkey" PRIMARY KEY ("key")
);

-- CreateTable
CREATE TABLE "ai_references" (
    "id" TEXT NOT NULL,
    "key" TEXT NOT NULL,
    "name" TEXT NOT NULL,
    "mimeType" TEXT NOT NULL,
    "size" INTEGER NOT NULL,
    "notes" TEXT,
    "ready" BOOLEAN NOT NULL DEFAULT false,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "ai_references_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "ai_reference_chunks" (
    "referenceId" TEXT NOT NULL,
    "index" INTEGER NOT NULL,
    "data" TEXT NOT NULL,

    CONSTRAINT "ai_reference_chunks_pkey" PRIMARY KEY ("referenceId","index")
);

-- CreateTable
CREATE TABLE "floor_plan_renders" (
    "id" TEXT NOT NULL,
    "planId" TEXT NOT NULL,
    "roomId" TEXT NOT NULL,
    "mimeType" TEXT NOT NULL,
    "data" TEXT NOT NULL,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "floor_plan_renders_pkey" PRIMARY KEY ("id")
);

-- CreateTable
CREATE TABLE "floor_plan_requests" (
    "id" TEXT NOT NULL,
    "planId" TEXT NOT NULL,
    "roomName" TEXT,
    "name" TEXT,
    "message" TEXT NOT NULL,
    "done" BOOLEAN NOT NULL DEFAULT false,
    "createdAt" TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT "floor_plan_requests_pkey" PRIMARY KEY ("id")
);

-- CreateIndex
CREATE INDEX "ai_usage_createdAt_idx" ON "ai_usage"("createdAt");

-- CreateIndex
CREATE INDEX "ai_usage_feature_idx" ON "ai_usage"("feature");

-- CreateIndex
CREATE INDEX "ai_references_key_idx" ON "ai_references"("key");

-- CreateIndex
CREATE INDEX "floor_plan_renders_planId_idx" ON "floor_plan_renders"("planId");

-- CreateIndex
CREATE INDEX "floor_plan_requests_planId_idx" ON "floor_plan_requests"("planId");

-- AddForeignKey
ALTER TABLE "ai_reference_chunks" ADD CONSTRAINT "ai_reference_chunks_referenceId_fkey" FOREIGN KEY ("referenceId") REFERENCES "ai_references"("id") ON DELETE CASCADE ON UPDATE CASCADE;

-- AddForeignKey
ALTER TABLE "floor_plan_renders" ADD CONSTRAINT "floor_plan_renders_planId_fkey" FOREIGN KEY ("planId") REFERENCES "floor_plans"("id") ON DELETE CASCADE ON UPDATE CASCADE;

-- AddForeignKey
ALTER TABLE "floor_plan_requests" ADD CONSTRAINT "floor_plan_requests_planId_fkey" FOREIGN KEY ("planId") REFERENCES "floor_plans"("id") ON DELETE CASCADE ON UPDATE CASCADE;

