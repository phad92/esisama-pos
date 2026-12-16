<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query';
import { calculateLineTax, GH_ACT_1151_DEFAULT_CONFIG } from '@esisama/tax-engine';
import type { TaxClass } from '@esisama/shared-types';
import { Barcode, Plus, Search, Tags } from 'lucide-vue-next';
import { catalogueApi } from '@/api/endpoints';
import { ApiClientError } from '@/api/errors';
import { useAuthStore } from '@/stores/auth';
import { useUiStore } from '@/stores/ui';
import { formatUtcTimestamp } from '@/utils/datetime';
import { decimalStringToMinor, formatGhsFromDecimal, formatGhsFromMinor } from '@/utils/money';
import BaseModal from '@/components/BaseModal.vue';
import StatusBadge from '@/components/StatusBadge.vue';

const auth = useAuthStore();
const ui = useUiStore();
const queryClient = useQueryClient();

const activeTab = ref<'products' | 'pricing' | 'categories'>('products');
const searchQuery = ref('');

const showProductModal = ref(false);
const showBarcodeModal = ref(false);
const showPriceModal = ref(false);
const selectedVariantForBarcode = ref<{ id: string; sku: string } | null>(null);
const barcodeInput = ref('');
const newCategoryName = ref('');

const productForm = reactive({
  name: '',
  sku: '',
  variant_name: 'Standard',
  barcode: '',
  category_id: '',
  tax_class: 'standard' as TaxClass,
  track_inventory: true,
  unit_price_ghs: '25.00',
  cost_price_ghs: '18.00',
});

const priceForm = reactive({
  price_list_id: '',
  variant_id: '',
  unit_price_ghs: '25.00',
  effective_from_utc: new Date().toISOString().slice(0, 16),
  effective_to_utc: '',
});

const { data: variantsData, isLoading: productsLoading } = useQuery({
  queryKey: ['products'],
  queryFn: () => catalogueApi.listProducts({ limit: 200 }),
});

const { data: categoriesData } = useQuery({
  queryKey: ['categories'],
  queryFn: () => catalogueApi.listCategories(),
});

const { data: priceListsData } = useQuery({
  queryKey: ['price-lists'],
  queryFn: () => catalogueApi.listPriceLists(),
});

const { data: pricesData } = useQuery({
  queryKey: ['product-prices'],
  queryFn: () => catalogueApi.listProductPrices(),
});

const { data: taxConfigsData } = useQuery({
  queryKey: ['tax-configs'],
  queryFn: () => catalogueApi.listTaxConfigs(),
});

const allVariants = computed(() => variantsData.value ?? []);
const filteredVariants = computed(() => {
  const q = searchQuery.value.trim().toLowerCase();
  if (!q) return allVariants.value;
  return allVariants.value.filter(
    (v) =>
      v.name.toLowerCase().includes(q) ||
      v.sku.toLowerCase().includes(q) ||
      v.barcodes.some((b) => b.toLowerCase().includes(q)),
  );
});

const categories = computed(() => categoriesData.value ?? []);
const priceLists = computed(() => priceListsData.value ?? []);
const productPrices = computed(() => pricesData.value ?? []);
const taxConfigs = computed(() => taxConfigsData.value ?? []);

const previewTaxBreakdown = computed(() => {
  try {
    const unitMinor = decimalStringToMinor(productForm.unit_price_ghs || '0');
    return calculateLineTax(
      { unitPriceMinor: unitMinor, quantity: 1, taxClass: productForm.tax_class },
      auth.tenant?.prices_include_tax ?? true,
      GH_ACT_1151_DEFAULT_CONFIG,
    );
  } catch {
    return null;
  }
});

const createProductMutation = useMutation({
  mutationFn: async () =>
    catalogueApi.createProduct({
      name: productForm.name.trim(),
      sku: productForm.sku.trim(),
      variant_name: productForm.variant_name.trim() || 'Default',
      barcodes: productForm.barcode.trim() ? [productForm.barcode.trim()] : [],
      category_id: productForm.category_id || null,
      tax_class: productForm.tax_class,
      track_inventory: productForm.track_inventory,
      unit_price: productForm.unit_price_ghs.trim(),
      cost_price: productForm.cost_price_ghs.trim() || '0.00',
    }),
  onSuccess: async () => {
    showProductModal.value = false;
    productForm.name = '';
    productForm.sku = '';
    productForm.barcode = '';
    await queryClient.invalidateQueries({ queryKey: ['products'] });
    ui.pushToast({ level: 'success', title: 'Product created', message: 'Synced to cloud catalogue.' });
  },
  onError: (err) => {
    const msg = err instanceof ApiClientError ? err.message : 'Could not create product.';
    ui.pushToast({
      level: 'error',
      title: 'Product save failed',
      message: msg,
      requestId: err instanceof ApiClientError ? err.requestId : undefined,
    });
  },
});

const addBarcodeMutation = useMutation({
  mutationFn: async () => {
    if (!selectedVariantForBarcode.value) throw new Error('No variant selected');
    return catalogueApi.addBarcode({
      variant_id: selectedVariantForBarcode.value.id,
      barcode: barcodeInput.value.trim(),
    });
  },
  onSuccess: async () => {
    showBarcodeModal.value = false;
    barcodeInput.value = '';
    await queryClient.invalidateQueries({ queryKey: ['products'] });
    ui.pushToast({ level: 'success', title: 'Barcode added' });
  },
});

const createCategoryMutation = useMutation({
  mutationFn: () => catalogueApi.createCategory({ name: newCategoryName.value.trim() }),
  onSuccess: async () => {
    newCategoryName.value = '';
    await queryClient.invalidateQueries({ queryKey: ['categories'] });
    ui.pushToast({ level: 'success', title: 'Category created' });
  },
});

const upsertPriceMutation = useMutation({
  mutationFn: () =>
    catalogueApi.upsertProductPrice({
      price_list_id: priceForm.price_list_id || priceLists.value[0]?.id || '',
      variant_id: priceForm.variant_id,
      unit_price: priceForm.unit_price_ghs.trim(),
      effective_from_utc: new Date(priceForm.effective_from_utc).toISOString(),
      effective_to_utc: priceForm.effective_to_utc ? new Date(priceForm.effective_to_utc).toISOString() : null,
    }),
  onSuccess: async () => {
    showPriceModal.value = false;
    await queryClient.invalidateQueries({ queryKey: ['product-prices'] });
    ui.pushToast({ level: 'success', title: 'Effective-dated price saved' });
  },
});

function openBarcodeModal(variantId: string, sku: string): void {
  selectedVariantForBarcode.value = { id: variantId, sku };
  barcodeInput.value = '';
  showBarcodeModal.value = true;
}
</script>

<template>
  <div class="space-y-6">
    <div class="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 class="text-xl font-bold tracking-tight">Catalogue, Barcodes & Pricing</h1>
        <p class="text-xs text-esisama-muted">
          Native Esisama UUIDv7 products, variants, barcodes, categories, and effective-dated price lists.
        </p>
      </div>

      <div class="flex items-center gap-2">
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg bg-esisama-emerald px-3.5 py-2 text-xs font-semibold text-white hover:bg-esisama-emerald-hover"
          @click="showProductModal = true"
        >
          <Plus class="h-4 w-4" />
          <span>New Product</span>
        </button>
      </div>
    </div>

    <!-- Tabs -->
    <div class="flex flex-wrap gap-2 border-b border-esisama-border pb-2">
      <button
        type="button"
        class="rounded-lg px-3 py-1.5 text-xs font-semibold"
        :class="activeTab === 'products' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted hover:bg-esisama-surface'"
        @click="activeTab = 'products'"
      >
        Products & Barcodes
      </button>
      <button
        type="button"
        class="rounded-lg px-3 py-1.5 text-xs font-semibold"
        :class="activeTab === 'pricing' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted hover:bg-esisama-surface'"
        @click="activeTab = 'pricing'"
      >
        Effective-Dated Prices & Tax Config
      </button>
      <button
        type="button"
        class="rounded-lg px-3 py-1.5 text-xs font-semibold"
        :class="activeTab === 'categories' ? 'bg-esisama-emerald text-white' : 'text-esisama-muted hover:bg-esisama-surface'"
        @click="activeTab = 'categories'"
      >
        Categories
      </button>
    </div>

    <!-- Products Tab -->
    <section v-if="activeTab === 'products'" class="space-y-4">
      <div class="relative max-w-sm">
        <Search class="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-esisama-muted" />
        <input
          v-model="searchQuery"
          type="search"
          placeholder="Search product name, SKU, or barcode..."
          class="w-full rounded-lg border border-esisama-border bg-esisama-surface py-2 pl-9 pr-3 text-xs text-esisama-text focus:border-esisama-emerald focus:outline-none"
        />
      </div>

      <div class="overflow-x-auto rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
        <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
          <thead class="bg-esisama-surface-alt text-esisama-muted">
            <tr>
              <th class="px-4 py-3 font-semibold">Product</th>
              <th class="px-4 py-3 font-semibold">Variant / SKU</th>
              <th class="px-4 py-3 font-semibold">Tax Treatment</th>
              <th class="px-4 py-3 font-semibold">Barcodes</th>
              <th class="px-4 py-3 text-right font-semibold">Price</th>
              <th class="px-4 py-3 font-semibold">Status</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-esisama-border">
            <tr v-if="productsLoading">
              <td colspan="6" class="px-4 py-6 text-center text-esisama-muted">Loading catalogue...</td>
            </tr>
            <tr v-else-if="filteredVariants.length === 0">
              <td colspan="6" class="px-4 py-6 text-center text-esisama-muted">No matching products found.</td>
            </tr>
            <tr v-for="variant in filteredVariants" :key="variant.variant_id" class="align-top hover:bg-esisama-surface-alt/50">
              <td class="px-4 py-3">
                <p class="font-semibold text-esisama-text">{{ variant.name }}</p>
                <p class="mt-0.5 text-[11px] text-esisama-muted">
                  v{{ variant.version }} · {{ variant.track_inventory ? 'Inventory tracked' : 'Non-stock' }}
                </p>
              </td>
              <td class="px-4 py-3">
                <p class="font-mono font-semibold">{{ variant.sku }}</p>
                <p class="text-[11px] text-esisama-muted">{{ variant.variant_name }}</p>
              </td>
              <td class="px-4 py-3">
                <StatusBadge
                  :tone="variant.tax_class === 'standard' ? 'info' : 'neutral'"
                  :label="variant.tax_class === 'standard' ? 'Act 1151 Standard (20%)' : variant.tax_class"
                />
              </td>
              <td class="px-4 py-3">
                <div class="flex flex-wrap items-center gap-1.5">
                  <span
                    v-for="bc in variant.barcodes"
                    :key="bc"
                    class="rounded bg-esisama-surface-alt px-1.5 py-0.5 font-mono text-[10px] text-esisama-muted"
                  >
                    {{ bc }}
                  </span>
                  <button
                    type="button"
                    class="inline-flex items-center gap-1 rounded border border-esisama-border px-1.5 py-0.5 text-[10px] font-medium hover:border-esisama-emerald"
                    @click="openBarcodeModal(variant.variant_id, variant.sku)"
                  >
                    <Barcode class="h-3 w-3" />
                    <span>Add</span>
                  </button>
                </div>
              </td>
              <td class="px-4 py-3 text-right font-semibold tabular-money">
                {{ formatGhsFromMinor(variant.unit_price_minor) }}
              </td>
              <td class="px-4 py-3">
                <StatusBadge :tone="variant.status === 'active' ? 'success' : 'warning'" :label="variant.status" />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- Effective-Dated Pricing & Tax Config Tab -->
    <section v-else-if="activeTab === 'pricing'" class="space-y-6">
      <div class="flex items-center justify-between">
        <h2 class="text-sm font-bold">Effective-Dated Product Prices</h2>
        <button
          type="button"
          class="inline-flex items-center gap-1.5 rounded-lg bg-esisama-emerald px-3 py-1.5 text-xs font-semibold text-white"
          @click="showPriceModal = true"
        >
          <Tags class="h-3.5 w-3.5" />
          <span>Set Price Rule</span>
        </button>
      </div>

      <div class="overflow-x-auto rounded-esisama border border-esisama-border bg-esisama-surface shadow-sm">
        <table class="min-w-full divide-y divide-esisama-border text-left text-xs">
          <thead class="bg-esisama-surface-alt text-esisama-muted">
            <tr>
              <th class="px-4 py-2.5 font-semibold">Price List</th>
              <th class="px-4 py-2.5 font-semibold">SKU / Product</th>
              <th class="px-4 py-2.5 text-right font-semibold">Unit Price</th>
              <th class="px-4 py-2.5 font-semibold">Effective From</th>
              <th class="px-4 py-2.5 font-semibold">Effective To</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-esisama-border">
            <tr v-for="price in productPrices" :key="price.id">
              <td class="px-4 py-2.5 font-medium">{{ price.price_list_name ?? price.price_list_id.slice(0, 8) }}</td>
              <td class="px-4 py-2.5">
                <span class="font-mono font-semibold">{{ price.sku ?? price.variant_id.slice(0, 8) }}</span>
                <span v-if="price.product_name"> — {{ price.product_name }}</span>
              </td>
              <td class="px-4 py-2.5 text-right font-semibold tabular-money">
                {{ formatGhsFromDecimal(price.unit_price) }}
              </td>
              <td class="px-4 py-2.5 text-esisama-muted">{{ formatUtcTimestamp(price.effective_from_utc) }}</td>
              <td class="px-4 py-2.5 text-esisama-muted">{{ formatUtcTimestamp(price.effective_to_utc) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="rounded-esisama border border-esisama-border bg-esisama-surface p-4 shadow-sm">
        <h3 class="text-sm font-bold">Active Jurisdiction Tax Configurations</h3>
        <div class="mt-3 space-y-2">
          <div
            v-for="cfg in taxConfigs"
            :key="cfg.id"
            class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 text-xs"
          >
            <div>
              <span class="font-mono font-semibold">{{ cfg.code }}</span>
              <span class="ml-2 text-esisama-muted">{{ cfg.name }}</span>
            </div>
            <div class="font-mono text-[11px]">
              VAT {{ cfg.vat_rate_bps / 100 }}% · NHIL {{ cfg.nhil_rate_bps / 100 }}% · GETFund {{ cfg.getfund_rate_bps / 100 }}%
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- Categories Tab -->
    <section v-else class="space-y-4">
      <form class="flex max-w-md gap-2" @submit.prevent="createCategoryMutation.mutate()">
        <input
          v-model="newCategoryName"
          type="text"
          required
          placeholder="New category name..."
          class="flex-1 rounded-lg border border-esisama-border bg-esisama-surface px-3 py-2 text-xs focus:border-esisama-emerald focus:outline-none"
        />
        <button
          type="submit"
          :disabled="createCategoryMutation.isPending.value"
          class="rounded-lg bg-esisama-emerald px-4 py-2 text-xs font-semibold text-white"
        >
          Add Category
        </button>
      </form>

      <div class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <div
          v-for="cat in categories"
          :key="cat.id"
          class="rounded-esisama border border-esisama-border bg-esisama-surface p-3.5 text-xs shadow-sm"
        >
          <p class="font-semibold text-esisama-text">{{ cat.name }}</p>
          <p class="mt-1 font-mono text-[10px] text-esisama-muted">v{{ cat.version }} · sort #{{ cat.sort_order }}</p>
        </div>
      </div>
    </section>

    <!-- Create Product Modal -->
    <BaseModal :open="showProductModal" title="Create Native Product" @close="showProductModal = false">
      <form class="space-y-3 text-xs" @submit.prevent="createProductMutation.mutate()">
        <div>
          <label class="block font-semibold">Product Name</label>
          <input
            v-model="productForm.name"
            type="text"
            required
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
          />
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">SKU</label>
            <input
              v-model="productForm.sku"
              type="text"
              required
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono"
            />
          </div>
          <div>
            <label class="block font-semibold">Initial Barcode</label>
            <input
              v-model="productForm.barcode"
              type="text"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono"
            />
          </div>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Category</label>
            <select
              v-model="productForm.category_id"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            >
              <option value="">Uncategorised</option>
              <option v-for="c in categories" :key="c.id" :value="c.id">{{ c.name }}</option>
            </select>
          </div>
          <div>
            <label class="block font-semibold">Tax Class (Ghana Act 1151)</label>
            <select
              v-model="productForm.tax_class"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            >
              <option value="standard">Standard (15% VAT + 2.5% NHIL + 2.5% GETFund)</option>
              <option value="zero-rate">Zero-Rated (0%)</option>
              <option value="exempt">Exempt (0%)</option>
            </select>
          </div>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Unit Price (GHS)</label>
            <input
              v-model="productForm.unit_price_ghs"
              type="text"
              pattern="^\d+(\.\d{1,2})?$"
              required
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 tabular-money"
            />
          </div>
          <div>
            <label class="block font-semibold">Cost Price (GHS)</label>
            <input
              v-model="productForm.cost_price_ghs"
              type="text"
              pattern="^\d+(\.\d{1,2})?$"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 tabular-money"
            />
          </div>
        </div>

        <label class="flex items-center gap-2 pt-1 font-medium">
          <input v-model="productForm.track_inventory" type="checkbox" class="rounded" />
          <span>Track stock movements in ledger</span>
        </label>

        <div
          v-if="previewTaxBreakdown"
          class="rounded-lg border border-esisama-border bg-esisama-surface-alt p-2.5 text-[11px]"
        >
          <p class="font-semibold text-esisama-text">Act 1151 Per-Unit Tax Preview:</p>
          <p class="mt-0.5 tabular-money text-esisama-muted">
            Net {{ formatGhsFromMinor(previewTaxBreakdown.netMinor) }} · NHIL
            {{ formatGhsFromMinor(previewTaxBreakdown.nhilMinor) }} · GETFund
            {{ formatGhsFromMinor(previewTaxBreakdown.getfundMinor) }} · VAT
            {{ formatGhsFromMinor(previewTaxBreakdown.vatMinor) }} · Total
            <strong class="text-esisama-text">{{ formatGhsFromMinor(previewTaxBreakdown.lineTotalMinor) }}</strong>
          </p>
        </div>

        <div class="flex justify-end gap-2 pt-2">
          <button
            type="button"
            class="rounded-lg border border-esisama-border px-3 py-1.5 font-semibold"
            @click="showProductModal = false"
          >
            Cancel
          </button>
          <button
            type="submit"
            :disabled="createProductMutation.isPending.value"
            class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white"
          >
            Save Product
          </button>
        </div>
      </form>
    </BaseModal>

    <!-- Add Barcode Modal -->
    <BaseModal
      :open="showBarcodeModal"
      title="Attach Barcode"
      :subtitle="selectedVariantForBarcode ? `SKU: ${selectedVariantForBarcode.sku}` : undefined"
      @close="showBarcodeModal = false"
    >
      <form class="space-y-3 text-xs" @submit.prevent="addBarcodeMutation.mutate()">
        <div>
          <label class="block font-semibold">EAN / UPC / Custom Barcode</label>
          <input
            v-model="barcodeInput"
            type="text"
            required
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 font-mono"
          />
        </div>
        <div class="flex justify-end gap-2">
          <button
            type="button"
            class="rounded-lg border border-esisama-border px-3 py-1.5 font-semibold"
            @click="showBarcodeModal = false"
          >
            Cancel
          </button>
          <button type="submit" class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white">
            Save Barcode
          </button>
        </div>
      </form>
    </BaseModal>

    <!-- Set Effective-Dated Price Modal -->
    <BaseModal :open="showPriceModal" title="Set Effective-Dated Price" @close="showPriceModal = false">
      <form class="space-y-3 text-xs" @submit.prevent="upsertPriceMutation.mutate()">
        <div>
          <label class="block font-semibold">Price List</label>
          <select
            v-model="priceForm.price_list_id"
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
          >
            <option v-for="pl in priceLists" :key="pl.id" :value="pl.id">{{ pl.name }}</option>
          </select>
        </div>
        <div>
          <label class="block font-semibold">Product Variant</label>
          <select
            v-model="priceForm.variant_id"
            required
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
          >
            <option value="" disabled>Select SKU...</option>
            <option v-for="v in allVariants" :key="v.variant_id" :value="v.variant_id">
              {{ v.name }} ({{ v.sku }})
            </option>
          </select>
        </div>
        <div>
          <label class="block font-semibold">Unit Price (GHS)</label>
          <input
            v-model="priceForm.unit_price_ghs"
            type="text"
            pattern="^\d+(\.\d{1,2})?$"
            required
            class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2 tabular-money"
          />
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block font-semibold">Effective From (UTC)</label>
            <input
              v-model="priceForm.effective_from_utc"
              type="datetime-local"
              required
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            />
          </div>
          <div>
            <label class="block font-semibold">Effective To (Optional)</label>
            <input
              v-model="priceForm.effective_to_utc"
              type="datetime-local"
              class="mt-1 w-full rounded-lg border border-esisama-border bg-esisama-surface-alt px-3 py-2"
            />
          </div>
        </div>
        <div class="flex justify-end gap-2 pt-2">
          <button
            type="button"
            class="rounded-lg border border-esisama-border px-3 py-1.5 font-semibold"
            @click="showPriceModal = false"
          >
            Cancel
          </button>
          <button type="submit" class="rounded-lg bg-esisama-emerald px-4 py-1.5 font-semibold text-white">
            Save Price
          </button>
        </div>
      </form>
    </BaseModal>
  </div>
</template>
