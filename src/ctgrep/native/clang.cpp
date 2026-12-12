// Observe the IR before optimization using Clang's -fpass-plugin interface.
#include "events.h"
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/Analysis/LoopInfo.h"
#include "llvm/IR/Dominators.h"
#include "llvm/Transforms/Utils/PromoteMemToReg.h"
#include "llvm/Passes/PassBuilder.h"
#if LLVM_VERSION_MAJOR >= 22
#include "llvm/Plugins/PassPlugin.h"
#else
#include "llvm/Passes/PassPlugin.h"
#endif

namespace ctgrep {
namespace {
enum Role { Other, Select, Control };
using Roles = std::map<Location, Role>;

void mark(Roles &View, const Instruction &I, Role Kind) {
  auto L = location(I.getDebugLoc());
  if (std::get<1>(L)) {
    auto &Old = View[L];
    Old = std::max(Old, Kind);
  }
}

// A loop may test i++ instead of the original load of i after rotation.
// Include a step of the tested stack slot only when it reads that same slot
// and its other operands are constants. Do not follow general memory aliases.
void markSteps(Roles &View, const LoadInst &Load, const LoopInfo &Loops) {
  const auto *Slot = dyn_cast<AllocaInst>(Load.getPointerOperand());
  const Loop *L = Loops.getLoopFor(Load.getParent());
  if (!Slot || !L)
    return;
  for (const User *U : Slot->users()) {
    const auto *Store = dyn_cast<StoreInst>(U);
    if (!Store || Store->getPointerOperand() != Slot || !L->contains(Store))
      continue;
    const auto *Step = dyn_cast<Instruction>(Store->getValueOperand());
    if (!Step || (!isa<BinaryOperator>(Step) && !isa<GetElementPtrInst>(Step)))
      continue;
    bool Same = false, OnlySlot = true;
    for (const Value *Op : Step->operands()) {
      if (isa<Constant>(Op))
        continue;
      const auto *Read = dyn_cast<LoadInst>(Op);
      if (Read && Read->getPointerOperand() == Slot)
        Same = true;
      else
        OnlySlot = false;
    }
    if (Same && OnlySlot) {
      mark(View, *Step, Control);
      mark(View, *Store, Control);
    }
  }
}

void markCondition(Roles &View, const Value *Root, Role Kind,
                   const LoopInfo &Loops) {
  SmallVector<const Value *, 8> Work{Root};
  SmallPtrSet<const Instruction *, 16> Seen;
  while (!Work.empty()) {
    const auto *I = dyn_cast<Instruction>(Work.pop_back_val());
    if (!I || !Seen.insert(I).second)
      continue;
    mark(View, *I, Kind);
    if (Kind == Control)
      if (auto *Load = dyn_cast<LoadInst>(I))
        markSteps(View, *Load, Loops);
    if (I->mayReadOrWriteMemory() || isa<CallBase>(I) || isa<AllocaInst>(I))
      continue;
    for (const Value *V : I->operands())
      Work.push_back(V);
  }
}

bool isSelection(const Instruction &I) {
  const auto *Call = dyn_cast<IntrinsicInst>(&I);
  if (!Call)
    return false;
  switch (Call->getIntrinsicID()) {
#if LLVM_VERSION_MAJOR >= 12
  case Intrinsic::smin:
  case Intrinsic::smax:
  case Intrinsic::umin:
  case Intrinsic::umax:
  case Intrinsic::abs:
#endif
  case Intrinsic::minnum:
  case Intrinsic::maxnum:
  case Intrinsic::minimum:
  case Intrinsic::maximum:
    return true;
  default:
    return false;
  }
}

// Restrict parameter identities to scalar comparisons of a single input.
// At the start of Clang's pipeline a parameter usually occupies a local slot.
unsigned conditionParameter(const Value *V, const DominatorTree &DT) {
  if (auto *Cmp = dyn_cast<ICmpInst>(V)) {
    if (!isa<ConstantInt>(Cmp->getOperand(1)))
      return 0;
    V = Cmp->getOperand(0);
  }
  while (auto *Cast = dyn_cast<CastInst>(V))
    V = Cast->getOperand(0);
  if (auto *Read = dyn_cast<LoadInst>(V)) {
    auto *Slot = dyn_cast<AllocaInst>(Read->getPointerOperand());
    if (!Slot || !isAllocaPromotable(Slot))
      return 0;
    const StoreInst *Write = nullptr;
    for (const User *U : Slot->users())
      if (auto *Store = dyn_cast<StoreInst>(U)) {
        if (Write || !DT.dominates(Store, Read))
          return 0;
        Write = Store;
      }
    if (!Write)
      return 0;
    V = Write->getValueOperand();
    while (auto *Cast = dyn_cast<CastInst>(V))
      V = Cast->getOperand(0);
  }
  auto *Arg = dyn_cast<Argument>(V);
  return Arg && Arg->getType()->isIntegerTy() ? Arg->getArgNo() + 1 : 0;
}

void observe(Function &F) {
  std::map<Location, unsigned> Predicates;
  Roles View;
  DominatorTree DT(F);
  LoopInfo Loops(DT);
  for (const Instruction &I : instructions(F)) {
    if (isa<DbgInfoIntrinsic>(I))
      continue;
    if (const Value *V = branchCondition(I)) {
      auto L = location(I.getDebugLoc());
      unsigned Param = conditionParameter(V, DT);
      auto [It, Fresh] = Predicates.emplace(L, Param);
      if (!Fresh && It->second != Param)
        It->second = 0;
      mark(View, I, Control);
      markCondition(View, V, Control, Loops);
    } else if (auto *S = dyn_cast<SelectInst>(&I)) {
      mark(View, I, Select);
      markCondition(View, S->getCondition(), Select, Loops);
    } else {
      mark(View, I,
           isa<CallBrInst>(I) ? Control
           : isSelection(I)   ? Select
                              : Other);
    }
  }
  json::Array Sites;
  for (const auto &[L, Kind] : View) {
    auto Site = at(L);
    Site.push_back(Kind == Control  ? "control"
                   : Kind == Select ? "select"
                                    : "other");
    if (auto It = Predicates.find(L); It != Predicates.end() && It->second)
      Site.push_back(It->second);
    Sites.push_back(std::move(Site));
  }
  emit(json::Object{{"function", F.getName()}, {"source", std::move(Sites)}});
}

void observeModule(Module &M, unsigned Level) {
  emit(json::Object{{"level", Level}, {"llvm", LLVM_VERSION_MAJOR}});
  for (Function &F : M)
    if (!F.isDeclaration())
      observe(F);
}

struct SourcePass : PassInfoMixin<SourcePass> {
  unsigned Level;
  explicit SourcePass(unsigned Level) : Level(Level) {}
  static bool isRequired() { return true; }
  PreservedAnalyses run(Module &M, ModuleAnalysisManager &) {
    observeModule(M, Level);
    return PreservedAnalyses::all();
  }
};

template <typename T> const T *unit(Any &IR) {
#if LLVM_VERSION_MAJOR < 16
  if (!any_isa<T>(IR))
    return nullptr;
#endif
  return any_cast<T>(&IR);
}

void afterPass(StringRef Name, Any IR) {
  if (const auto *F = unit<const Function *>(IR))
    traceIR(Name, **F);
  else if (const auto *M = unit<const Module *>(IR)) {
    for (const Function &F : **M)
      traceIR(Name, F);
  } else if (const auto *L = unit<const Loop *>(IR))
    traceIR(Name, *(*L)->getHeader()->getParent());
  else if (const auto *S = unit<const LazyCallGraph::SCC *>(IR))
    for (const auto &N : **S)
      traceIR(Name, N.getFunction());
}

void registerPasses(PassBuilder &PB) {
  auto *PIC = PB.getPassInstrumentationCallbacks();
#if LLVM_VERSION_MAJOR <= 11
  // These releases skip pipeline-start at O0 and omit the level.
  // Read the level at pipeline construction time and observe the first
  // module immediately before execution, including the minimal O0 pipeline.
  auto Level = std::make_shared<unsigned>(0);
  PB.registerOptimizerLastEPCallback([Level](auto &, auto OL) {
#if LLVM_VERSION_MAJOR == 10
    *Level = OL == PassBuilder::Os || OL == PassBuilder::Oz ? 2 : OL;
#else
    *Level = OL.getSpeedupLevel();
#endif
  });
  if (PIC)
    PIC->registerBeforePassCallback(
        [Level, Seen = false](StringRef, Any IR) mutable {
          if (!Seen)
            if (auto *M = unit<const Module *>(IR)) {
              Seen = true;
              // DominatorTree's constructor takes a mutable Function.
              observeModule(const_cast<Module &>(**M), *Level);
            }
          return true;
        });
#else
  PB.registerPipelineStartEPCallback([](ModulePassManager &PM, auto Level) {
    PM.addPass(SourcePass(Level.getSpeedupLevel()));
  });
#endif
  if (PIC && std::getenv("CTGREP_TRACE"))
    PIC->registerAfterPassCallback([](StringRef Name, Any IR, const auto &...) {
      afterPass(Name, std::move(IR));
    });
}
} // namespace
} // namespace ctgrep

extern "C" LLVM_ATTRIBUTE_WEAK llvm::PassPluginLibraryInfo
llvmGetPassPluginInfo() {
  llvm::PassPluginLibraryInfo Info{LLVM_PLUGIN_API_VERSION, "CTgrep",
                                   LLVM_VERSION_STRING, ctgrep::registerPasses};
#if LLVM_VERSION_MAJOR >= 22
  // Clang now hands the plugin its configured target machine. This is a
  // separate analysis invocation, so there is no object file to write.
  Info.PreCodeGenCallback = [](llvm::Module &M, llvm::TargetMachine &TM,
                               llvm::CodeGenFileType,
                               llvm::raw_pwrite_stream &) {
    ctgrep::codegen(M, TM);
    return true;
  };
#endif
  return Info;
}
