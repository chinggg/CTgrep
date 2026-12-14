// Use the target's own instruction selection and machine pass pipeline. The
// last pass is a read-only observer in place of LLVM's assembly printer.
#include "events.h"
#include "llvm/ADT/StringSwitch.h"
#include "llvm/Analysis/TargetTransformInfo.h"
#include "llvm/CodeGen/MachineFunctionPass.h"
#include "llvm/CodeGen/MachineModuleInfo.h"
#include "llvm/CodeGen/TargetInstrInfo.h"
#include "llvm/CodeGen/MachineRegisterInfo.h"
#include "llvm/CodeGen/TargetPassConfig.h"
#include "llvm/IR/LegacyPassManager.h"
#include "llvm/PassRegistry.h"
#if LLVM_VERSION_MAJOR < 22
#include "llvm/IRReader/IRReader.h"
#include "llvm/InitializePasses.h"
#if LLVM_VERSION_MAJOR >= 14
#include "llvm/MC/TargetRegistry.h"
#else
#include "llvm/Support/TargetRegistry.h"
#endif
#include "llvm/Support/CommandLine.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/TargetSelect.h"
#endif

namespace ctgrep {
namespace {
StringRef opcode(const MachineInstr &I) {
  return I.getMF()->getSubtarget().getInstrInfo()->getName(I.getOpcode());
}

bool isSelect(const MachineInstr &I) {
  if (I.isSelect())
    return true;
  const auto &Desc = I.getDesc();
  if (Desc.getNumDefs() != 1 || I.isTerminator() || I.isCall())
    return false;
  const auto &MF = *I.getMF();
  const auto &Target = MF.getTarget().getTargetTriple();
  if (Target.isARM() || Target.isThumb())
    return (Desc.isMoveReg() || Desc.isMoveImmediate()) &&
           MF.getSubtarget().getInstrInfo()->isPredicated(I);

  // The concrete conditional moves on these targets lack MCID::Select.
  // Match TableGen families only within their target. The operands and
  // register dependencies still come from the MachineInstr itself.
  const auto Name = opcode(I);
  if (Target.isX86())
    return StringSwitch<bool>(Name)
        .StartsWith("CMOV", true)
        .StartsWith("CFCMOV", true)
        .Default(false);
  if (Target.isAArch64())
    return StringSwitch<bool>(Name)
        .Cases("CSELWr", "CSELXr", "CSINCWr", "CSINCXr", true)
        .Cases("CSINVWr", "CSINVXr", "CSNEGWr", "CSNEGXr", true)
        .Cases("FCSELDrrr", "FCSELHrrr", "FCSELSrrr", true)
        .Default(false);
  if (Target.isMIPS())
    return StringSwitch<bool>(Name)
        .StartsWith("MOVN_", true)
        .StartsWith("MOVZ_", true)
        .StartsWith("MOVT_", true)
        .StartsWith("MOVF_", true)
        .StartsWith("SELNEZ", true)
        .StartsWith("SELEQZ", true)
        .Default(false);
  if (Target.isRISCV())
    return StringSwitch<bool>(Name)
        .Cases("CZERO_EQZ", "CZERO_NEZ", "PseudoCCMOVGPR", "PseudoCCMOVGPRNoX0",
               true)
        .Default(false);
  return false;
}

bool stackFailure(const MachineBasicBlock &B) {
  for (const auto &I : B.instrs())
    if (I.isCall())
      for (const auto &Op : I.operands())
        if ((Op.isGlobal() &&
             Op.getGlobal()->getName() == "__stack_chk_fail") ||
            (Op.isSymbol() &&
             StringRef(Op.getSymbolName()) == "__stack_chk_fail"))
          return true;
  return false;
}

using Registers = SmallVector<Register, 4>;

Registers address(const MachineInstr &I, const TargetRegisterInfo &TRI) {
  Registers Result;
  const auto *TII = I.getMF()->getSubtarget().getInstrInfo();
  // TableGen marks the operands of a complex addressing mode together.
  unsigned N = 0;
  for (const auto &Desc : I.getDesc().operands()) {
    if (N >= I.getNumOperands())
      break;
    const auto &Op = I.getOperand(N++);
    if (Desc.OperandType == MCOI::OPERAND_MEMORY && Op.isReg() && Op.isUse() &&
        Op.getReg())
      Result.push_back(Op.getReg());
  }
  if (!Result.empty())
    return Result;
  int64_t Offset;
#if LLVM_VERSION_MAJOR == 10
  const MachineOperand *Base = nullptr;
  if (TII->getMemOperandWithOffset(I, Base, Offset, &TRI) && Base &&
      Base->isReg() && Base->getReg()) {
    Result.push_back(Base->getReg());
    return Result;
  }
#else
  SmallVector<const MachineOperand *, 2> Bases;
  bool Scalable;
#if LLVM_VERSION_MAJOR >= 19
  auto Width = LocationSize::beforeOrAfterPointer();
#else
  unsigned Width;
#endif
  if (TII->getMemOperandsWithOffsetWidth(I, Bases, Offset, Scalable, Width,
                                         &TRI)) {
    for (const MachineOperand *Op : Bases)
      if (Op->isReg() && Op->getReg())
        Result.push_back(Op->getReg());
    return Result;
  }
#endif
  // With a pure load, an explicit register input can form its address.
  // For stores we need positive evidence to distinguish the stored value.
  if (I.mayLoad() && !I.mayStore())
    for (const auto &Op : I.explicit_uses())
      if (Op.isReg() && Op.isUse() && Op.getReg() && !Op.isUndef())
        Result.push_back(Op.getReg());
  return Result;
}

// A value can reach an address through copies and arithmetic in one block.
// Use the target register units for aliasing, including partial-register kills.
class Dataflow {
  const TargetRegisterInfo &TRI;
  std::map<Register, const MachineInstr *> Origins;

  const MachineInstr *lookup(Register R) const {
    for (auto [Reg, Def] : Origins)
      if (TRI.regsOverlap(R, Reg))
        return Def;
    return nullptr;
  }

public:
  explicit Dataflow(const TargetRegisterInfo &TRI) : TRI(TRI) {}

  const MachineInstr *step(const MachineInstr &I) {
    if (I.isCall() || I.isInlineAsm()) {
      Origins.clear();
      return nullptr;
    }
    const MachineInstr *Hit = nullptr;
    if (!Origins.empty() && I.mayLoadOrStore())
      for (auto R : address(I, TRI))
        if ((Hit = lookup(R)))
          break;
    const MachineInstr *Value = nullptr;
    if (isSelect(I))
      Value = &I;
    else if (!Origins.empty() && !I.mayLoadOrStore())
      for (const auto &Op : I.explicit_uses())
        if (Op.isReg() && Op.isUse() && Op.getReg() && !Op.isUndef() &&
            (Value = lookup(Op.getReg())))
          break;
    for (auto It = Origins.begin(); It != Origins.end();) {
      if (I.modifiesRegister(It->first, &TRI))
        It = Origins.erase(It);
      else
        ++It;
    }
    if (Value)
      for (const auto &Op : I.defs())
        if (Op.isReg() && Op.getReg())
          Origins[Op.getReg()] = Value;
    return Hit;
  }
};

// A select folded into an existing branch can inherit the branch's location.
// Accept a different predicate only if the target recognizes the comparison,
// and an unmodified entry register agrees with a select in the optimized IR.
unsigned selectionParameter(const MachineInstr &Branch) {
  const auto &MF = *Branch.getMF();
  const auto &F = MF.getFunction();
  if (Branch.getParent() != &MF.front() || !Branch.getDebugLoc() ||
      Branch.getDebugLoc()->getInlinedAt() || !F.getSubprogram() ||
      !F.getSubprogram()->getType() ||
      F.getSubprogram()->getType()->getTypeArray().size() != F.arg_size() + 1)
    return 0;
  auto *Cmp = Branch.getPrevNode();
  while (Cmp && Cmp->isMetaInstruction())
    Cmp = Cmp->getPrevNode();
  if (!Cmp || Cmp->mayLoadOrStore() || !Cmp->isCompare())
    return 0;
  const auto *TRI = MF.getSubtarget().getRegisterInfo();
  if (!llvm::any_of(Branch.operands(), [&](const MachineOperand &Op) {
        return Op.isReg() && Op.isUse() && Op.getReg() &&
               Cmp->definesRegister(Op.getReg(), TRI);
      }))
    return 0;
#if LLVM_VERSION_MAJOR == 10
  unsigned Input, Other;
#else
  Register Input, Other;
#endif
#if LLVM_VERSION_MAJOR < 14
  int Mask, Value;
#else
  int64_t Mask, Value;
#endif
  const auto *TII = MF.getSubtarget().getInstrInfo();
  if (!TII->analyzeCompare(*Cmp, Input, Other, Mask, Value) || Other ||
      !Input || !Mask || !MF.getRegInfo().isLiveIn(Input))
    return 0;

  unsigned Param = 0;
  for (const auto &I : MF.front().instrs()) {
    if (&I == Cmp)
      break;
    if (!I.isMetaInstruction() && I.modifiesRegister(Input, TRI))
      return 0;
    if (I.getOpcode() != TargetOpcode::DBG_VALUE || I.isIndirectDebugValue() ||
        !I.getOperand(0).isReg() || I.getOperand(0).getReg() != Input)
      continue;
    auto *Var = I.getDebugVariable();
    if (Var->getScope() == F.getSubprogram() && Var->getArg()) {
      if (Param && Param != Var->getArg())
        return 0;
      Param = Var->getArg();
    }
  }
  if (!Param || Param > F.arg_size())
    return 0;
  for (const auto &I : instructions(F))
    if (const auto *S = dyn_cast<SelectInst>(&I))
      if (S->getDebugLoc() == Branch.getDebugLoc() &&
          S->getCondition() == F.getArg(Param - 1))
        return Param;
  return 0;
}

struct FinalPass : MachineFunctionPass {
  static char ID;
  FinalPass() : MachineFunctionPass(ID) {}
  StringRef getPassName() const override {
    return "CTgrep machine observations";
  }
  void getAnalysisUsage(AnalysisUsage &AU) const override {
    AU.setPreservesAll();
    MachineFunctionPass::getAnalysisUsage(AU);
  }
  bool runOnMachineFunction(MachineFunction &MF) override {
    const bool Explain = std::getenv("CTGREP_EXPLAIN");
    json::Array Decisions, Listing;
    SmallPtrSet<const MachineBasicBlock *, 4> Guards;
    for (const auto &B : MF)
      if (stackFailure(B))
        Guards.insert(&B);
    for (const auto &B : MF) {
      Dataflow Flow(*MF.getSubtarget().getRegisterInfo());
      for (const auto &I : B.instrs()) {
        if (I.isMetaInstruction() || I.isBundle())
          continue;
        const auto *Selected = Flow.step(I);
        bool Branch = I.isConditionalBranch(MachineInstr::IgnoreBundle);
        unsigned Param = Branch ? selectionParameter(I) : 0;
        if (Explain) {
          std::string Text;
          raw_string_ostream OS(Text);
          I.print(OS);
          Listing.push_back(
              json::Object{{"block", B.getNumber()},
                           {"at", at(location(I.getDebugLoc()))},
                           {"text", StringRef(OS.str()).trim().str()},
                           {"opcode", opcode(I)},
                           {"branch", Branch},
                           {"parameter", Param},
                           {"select", isSelect(I)}});
        }
        if (!Branch && !Selected)
          continue;
        json::Object D{{"at", at(location(I.getDebugLoc()))},
                       {"instruction", opcode(I)}};
        if (Branch) {
          if (Param)
            D["parameter"] = Param;
          D["guard"] = llvm::any_of(B.successors(), [&](const auto *Succ) {
            return Guards.count(Succ);
          });
        }
        if (Selected) {
          auto Origin = at(location(Selected->getDebugLoc()));
          Origin.push_back(opcode(*Selected));
          D["select"] = std::move(Origin);
        }
        Decisions.push_back(std::move(D));
      }
    }
    emit(json::Object{{"function", MF.getName()},
                      {"code", std::move(Decisions)},
                      {"listing", std::move(Listing)}});
    return false;
  }
};
char FinalPass::ID;

// The legacy back end has no after-pass callbacks. Its public PassManagerBase
// interface lets us schedule a preserving observer after each function pass.
struct Observe : FunctionPass {
  static char ID;
  std::string Name;
  explicit Observe(std::string Name)
      : FunctionPass(ID), Name(std::move(Name)) {}
  void getAnalysisUsage(AnalysisUsage &AU) const override {
    AU.setPreservesAll();
    AU.addRequired<MachineModuleInfoWrapperPass>();
  }
  StringRef getPassName() const override { return "CTgrep pass observations"; }
  bool runOnFunction(Function &F) override {
    auto &MMI = getAnalysis<MachineModuleInfoWrapperPass>().getMMI();
    const auto *MF = MMI.getMachineFunction(F);
    if (!MF || MF->empty()) {
      traceIR(Name, F);
      return false;
    }
    Decisions Now;
    for (const auto &B : *MF)
      for (const auto &I : B.instrs()) {
        if (I.isMetaInstruction() || I.isBundle() || !I.getDebugLoc())
          continue;
        if (I.isConditionalBranch(MachineInstr::IgnoreBundle))
          Now.emplace(location(I.getDebugLoc()), ("branch " + opcode(I)).str());
        else if (isSelect(I))
          Now.emplace(location(I.getDebugLoc()), ("select " + opcode(I)).str());
      }
    snapshot("machine code", Name, F.getName(), std::move(Now));
    return false;
  }
};
char Observe::ID;

struct Pipeline : legacy::PassManager {
  bool Trace = std::getenv("CTGREP_TRACE");
  void add(Pass *P) override {
    StringRef Argument;
    if (auto *Info =
            PassRegistry::getPassRegistry()->getPassInfo(P->getPassID()))
      Argument = Info->getPassArgument();
    // The MachineOutliner moves repeated instruction sequences unchanged into
    // new functions without source locations. A selection and the address it
    // forms can end up on either side of a call. Observe the code before
    // outlining, where each sequence keeps its function and locations.
    if (Argument == "machine-outliner") {
      delete P;
      return;
    }
    if (!Trace || P->getPassKind() != PT_Function)
      return PassManager::add(P);
    std::string Name = P->getPassName().str();
    if (!Argument.empty())
      Name += (" (" + Argument + ")").str();
    PassManager::add(P);
    PassManager::add(new Observe(std::move(Name)));
  }
};
} // namespace

void codegen(Module &M, TargetMachine &TM) {
  Pipeline PM;
#if LLVM_VERSION_MAJOR < 20
  auto *Machine = static_cast<LLVMTargetMachine *>(&TM);
#else
  auto *Machine = &TM;
#endif
  PM.add(createTargetTransformInfoWrapperPass(TM.getTargetIRAnalysis()));
  auto *Config = Machine->createPassConfig(PM);
  if (!Config)
    report_fatal_error("target has no LLVM code generation pipeline");
  PM.add(Config);
  PM.add(new MachineModuleInfoWrapperPass(Machine));
  if (Config->addISelPasses())
    report_fatal_error("target cannot select machine instructions");
  Config->addMachinePasses();
  Config->setInitialized();
  PM.Trace = false;
  PM.add(new FinalPass());
  PM.run(M);
  emit(json::Object{{"target", TM.getTargetTriple().str()}});
}
} // namespace ctgrep

#if LLVM_VERSION_MAJOR < 22
// Before LLVM 22, Clang has no plugin callback between the optimizer and
// code generation. Read Clang's optimized bitcode with the matching libLLVM.
using namespace llvm;
static cl::opt<std::string> Input(cl::Positional, cl::Required);
static cl::opt<unsigned> Level("ctgrep-level", cl::Required);

int main(int argc, char **argv) {
  InitializeAllTargets();
  InitializeAllTargetMCs();
  InitializeAllAsmPrinters();
  InitializeAllAsmParsers();
  PassRegistry &R = *PassRegistry::getPassRegistry();
  initializeCore(R);
  initializeCodeGen(R);
  initializeScalarOpts(R);
  initializeTransformUtils(R);
  initializeAnalysis(R);
  initializeTarget(R);
  cl::ParseCommandLineOptions(argc, argv);
  LLVMContext C;
  SMDiagnostic Error;
  auto M = parseIRFile(Input, Error, C);
  if (!M) {
    Error.print(argv[0], errs());
    return 1;
  }
  const auto &Triple = M->getTargetTriple();
  std::string Why;
  const Target *T = TargetRegistry::lookupTarget(Triple, Why);
  if (!T) {
    errs() << Why << '\n';
    return 1;
  }
  TargetOptions Options;
  if (auto *ABI = dyn_cast_or_null<MDString>(M->getModuleFlag("target-abi")))
    Options.MCOptions.ABIName = ABI->getString().str();
  auto Relocation =
      M->getPICLevel() == PICLevel::NotPIC ? Reloc::Static : Reloc::PIC_;
#if LLVM_VERSION_MAJOR < 18
  auto Opt = static_cast<CodeGenOpt::Level>(Level.getValue());
#else
  auto Opt = static_cast<CodeGenOptLevel>(Level.getValue());
#endif
  std::unique_ptr<TargetMachine> TM(T->createTargetMachine(
      Triple, "", "", Options, Relocation, M->getCodeModel(), Opt));
  if (!TM || TM->createDataLayout() != M->getDataLayout()) {
    errs() << "LLVM target does not match the bitcode data layout\n";
    return 1;
  }
  ctgrep::codegen(*M, *TM);
}
#endif
