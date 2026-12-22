<template>
  <el-dialog
    :model-value="visible"
    @update:model-value="onUpdateVisible"
    :title="dialogTitle"
    :width="dialogWidth"
    append-to-body
    style="margin-top: 60px;"
  >
    <hr />
    <span>在下列表格中选择参与横向查找的股票集合</span>
    <div class="pool-controls">
      <el-input v-model="keyword" placeholder="搜索股票代码或名称" clearable />
      <el-checkbox v-model="favoritesOnly">仅显示我的自选</el-checkbox>
    </div>
    <div class="pool-selection">
      <el-checkbox
        :model-value="allVisibleSelected"
        :indeterminate="someVisibleSelected && !allVisibleSelected"
        :disabled="visibleStocks.length === 0"
        @change="selectVisible"
      >全选当前列表</el-checkbox>
      <span>已选 {{ selectedCodes.size }} 只 / 共 {{ availableStocks.length }} 只</span>
    </div>
    <el-table :data="visibleStocks" row-key="code" height="360" empty-text="没有匹配的股票">
      <el-table-column width="55">
        <template #default="{ row }">
          <el-checkbox :model-value="selectedCodes.has(row.code)" @change="checked => selectStock(row.code, checked)" />
        </template>
      </el-table-column>
      <el-table-column prop="code" label="股票代码" width="120" />
      <el-table-column prop="name" label="股票名称" />
      <el-table-column label="我的自选" width="100">
        <template #default="{ row }">{{ row.isSelected ? '是' : '' }}</template>
      </el-table-column>
    </el-table>
    <template #footer>
      <el-button @click="onUpdateVisible(false)">取消</el-button>
      <el-button type="primary" @click="onConfirm">确认</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
/* global defineProps, defineEmits */
import { computed, ref, watch } from "vue";
import { useStore } from "vuex";
import { ElMessage } from "element-plus";

const props = defineProps({
  visible: { type: Boolean, default: false },
  dialogTitle: { type: String, default: "选择待查找股票集合" },
  dialogWidth: { type: [String, Number], default: "650" }
});
const emit = defineEmits(["close", "update:model-value"]);
const store = useStore();
const keyword = ref("");
const favoritesOnly = ref(false);
const selectedCodes = ref(new Set());

// 保留默认股票池，缩小范围后仍可重新选择原有股票。
const knownPoolStocks = ref(new Map());
const currentPool = computed(() => store.state.searchInfo.stockList);
const availableStocks = computed(() => {
  const stocks = new Map(knownPoolStocks.value);
  for (const stock of currentPool.value) stocks.set(stock.code, stock);
  for (const stock of store.state.stockList) {
    stocks.set(stock.code, { ...stocks.get(stock.code), ...stock });
  }
  return Array.from(stocks.values());
});
const visibleStocks = computed(() => {
  const query = keyword.value.trim().toLowerCase();
  return availableStocks.value.filter(stock =>
    (!favoritesOnly.value || stock.isSelected) &&
    (String(stock.code).toLowerCase().includes(query) ||
      String(stock.name || "").toLowerCase().includes(query))
  );
});
const allVisibleSelected = computed(() =>
  visibleStocks.value.length > 0 &&
  visibleStocks.value.every(stock => selectedCodes.value.has(stock.code))
);
const someVisibleSelected = computed(() =>
  visibleStocks.value.some(stock => selectedCodes.value.has(stock.code))
);

watch(currentPool, pool => {
  for (const stock of pool) knownPoolStocks.value.set(stock.code, stock);
  if (props.visible) selectedCodes.value = new Set(pool.map(stock => stock.code));
}, { immediate: true });

watch(() => props.visible, visible => {
  if (visible) {
    keyword.value = "";
    favoritesOnly.value = false;
    selectedCodes.value = new Set(currentPool.value.map(stock => stock.code));
  }
}, { immediate: true });

const selectStock = (code, checked) => {
  if (checked) selectedCodes.value.add(code);
  else selectedCodes.value.delete(code);
};
const selectVisible = checked => {
  visibleStocks.value.forEach(stock => selectStock(stock.code, checked));
};
const onUpdateVisible = visible => {
  emit("update:model-value", visible);
  if (!visible) emit("close");
};
const onConfirm = () => {
  const selectedStocks = availableStocks.value.filter(stock => selectedCodes.value.has(stock.code));
  if (!selectedStocks.length) {
    ElMessage.warning("请至少选择一只股票");
    return;
  }
  store.state.searchInfo.stockList = selectedStocks;
  onUpdateVisible(false);
};
</script>

<style scoped>
.pool-controls,
.pool-selection {
  display: flex;
  align-items: center;
  gap: 16px;
  margin: 16px 0;
}
.pool-controls .el-input {
  flex: 1;
}
.pool-selection {
  justify-content: space-between;
}
</style>
