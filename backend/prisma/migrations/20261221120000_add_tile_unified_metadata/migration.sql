-- AlterTable
-- Additive and backward compatible: three nullable columns, no defaults, no data rewrite. Existing tiles keep NULL.
ALTER TABLE "tiles" ADD COLUMN     "metadataReason" TEXT,
ADD COLUMN     "metadataStatus" TEXT,
ADD COLUMN     "sku" TEXT;
