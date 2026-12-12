// GCC provides both boundaries as plugin extension points. GIMPLE after CFG
// construction and RTL just before final assembly use the same location_t.
#include <algorithm>
#include <map>
#include <set>
#include <string>
#include <vector>
#include "gcc-plugin.h"
#include "plugin-version.h"
#include "context.h"
#include "tree.h"
#include "tree-pass.h"
#include "basic-block.h"
#include "gimple.h"
#include "gimple-iterator.h"
#include "rtl.h"
#include "rtl-iter.h"
#include "memmodel.h"
#include "diagnostic-core.h"
#include "emit-rtl.h"
#include "json.h"
#include "pretty-print.h"
#include "print-rtl.h"

int plugin_is_GPL_compatible;

namespace {
#if GCCPLUGIN_VERSION_MAJOR == 9
// GCC 9's json::number uses %g, which rounds seven-digit line numbers.
struct Integer : json::value {
  int Value;
  explicit Integer(int Value) : Value(Value) {}
  json::kind get_kind() const override { return json::JSON_NUMBER; }
  void print(pretty_printer *PP) const override { pp_decimal_int(PP, Value); }
};
#else
using Integer = json::integer_number;
#endif

FILE *Output;
void emit(const json::object &Event) {
#if GCCPLUGIN_VERSION_MAJOR >= 14
  Event.dump(Output, false);
#else
  Event.dump(Output);
#endif
  fputc('\n', Output);
}

const char *symbol(function *F) {
  return IDENTIFIER_POINTER(DECL_ASSEMBLER_NAME(F->decl));
}

json::array *location(location_t Loc) {
  auto *At = new json::array();
  auto Pos = expand_location(Loc);
  At->append(new json::string(Pos.file ? Pos.file : ""));
  At->append(new Integer(Pos.line));
  At->append(new Integer(Pos.column));
  return At;
}

enum class Role { Other, Select, Control };

template <typename Visitor> void visitGimple(function *F, Visitor Visit) {
  basic_block B;
  FOR_EACH_BB_FN(B, F) {
    for (auto It = gsi_start_bb(B); !gsi_end_p(It); gsi_next(&It)) {
      const auto *I = gsi_stmt(It);
      if (!gimple_has_location(I) || is_gimple_debug(I))
        continue;
      Role Kind = Role::Other;
      if (gimple_code(I) == GIMPLE_COND || gimple_code(I) == GIMPLE_SWITCH)
        Kind = Role::Control;
      else if (is_gimple_assign(I) && gimple_assign_rhs_code(I) == COND_EXPR)
        Kind = Role::Select;
      Visit(gimple_location(I), Kind);
    }
  }
}

bool selection(const_rtx Set) {
  return Set && REG_P(SET_DEST(Set)) && GET_CODE(SET_SRC(Set)) == IF_THEN_ELSE;
}

using Decisions = std::set<std::pair<location_t, Role>>;
struct Trace {
  Decisions Last;
  bool RTL = false;
  bool Seen = false;
};
std::map<unsigned, Trace> Traces;

// PLUGIN_PASS_EXECUTION runs before each enabled pass. A change can be
// attributed to its predecessor only across consecutive observations of
// the same function. After an IPA boundary, report a before-pass snapshot.
void beforePass(void *Data, void *) {
  static unsigned PreviousFunction;
  static std::string PreviousPass;
  auto *Pass = static_cast<opt_pass *>(Data);
  auto State = cfun ? Traces.find(DECL_UID(cfun->decl)) : Traces.end();
  if (State == Traces.end() ||
      (!cfun->cfg && !(cfun->curr_properties & PROP_rtl)) ||
      (Pass->type != GIMPLE_PASS && Pass->type != RTL_PASS)) {
    PreviousPass.clear();
    return;
  }
  bool RTL = cfun->curr_properties & PROP_rtl;
  Decisions Now;
  if (RTL) {
    for (auto *I = get_insns(); I; I = next_insn(I)) {
      if (!NONDEBUG_INSN_P(I) || !INSN_LOCATION(I))
        continue;
      if (JUMP_P(I) && any_condjump_p(I))
        Now.emplace(INSN_LOCATION(I), Role::Control);
      else if (selection(single_set(I)))
        Now.emplace(INSN_LOCATION(I), Role::Select);
    }
  } else {
    visitGimple(cfun, [&](location_t Loc, Role Kind) {
      if (Kind != Role::Other)
        Now.emplace(Loc, Kind);
    });
  }
  auto &T = State->second;
  const char *Name = Pass->name ? Pass->name : "unnamed pass";
  if (!T.Seen || RTL != T.RTL || T.Last != Now) {
    json::object Event;
    const bool After =
        PreviousFunction == State->first && !PreviousPass.empty();
    Event.set("function", new json::string(symbol(cfun)));
    Event.set("phase", new json::string(RTL ? "RTL" : "GIMPLE"));
    Event.set("pass", new json::string(After ? PreviousPass.c_str() : Name));
    if (!After)
      Event.set("before", new json::literal(true));
    auto *Items = new json::array();
    for (auto [Loc, Kind] : Now) {
      auto *Item = new json::array();
      Item->append(location(Loc));
      Item->append(new json::string(Kind == Role::Control ? "conditional branch"
                                                          : "select"));
      Items->append(Item);
    }
    Event.set("decisions", Items);
    emit(Event);
    T = {std::move(Now), RTL, true};
  }
  PreviousFunction = State->first;
  PreviousPass = Name;
}

const pass_data SourceData = {
    GIMPLE_PASS, "ctgrep-source", OPTGROUP_NONE, TV_NONE, PROP_cfg, 0, 0, 0, 0};

struct SourcePass : gimple_opt_pass {
  SourcePass() : gimple_opt_pass(SourceData, g) {}
  unsigned execute(function *F) override {
    json::object Event;
    auto *Sites = new json::array();
    if (std::getenv("CTGREP_TRACE"))
      Traces.try_emplace(DECL_UID(F->decl));
    visitGimple(F, [&](location_t Loc, Role Kind) {
      auto *Site = location(Loc);
      Site->append(new json::string(Kind == Role::Control  ? "control"
                                    : Kind == Role::Select ? "select"
                                                           : "other"));
      Sites->append(Site);
    });
    Event.set("function", new json::string(symbol(F)));
    Event.set("source", Sites);
    emit(Event);
    return 0;
  }
};

const char *opcode(const rtx_insn *I) {
  return INSN_CODE(I) < 0 ? GET_RTX_NAME(GET_CODE(PATTERN(I)))
                          : get_insn_name(INSN_CODE(I));
}

// GCC has released its CFG before the final pass. Use the actual jump
// target and fallthrough, stopping at the first transfer of control.
bool stackFailureAfter(rtx_insn *Start) {
  for (auto *I = next_insn(Start); I; I = next_insn(I)) {
    if (LABEL_P(I) || JUMP_P(I) || BARRIER_P(I))
      return false;
    if (CALL_P(I)) {
#if GCCPLUGIN_VERSION_MAJOR == 9
      rtx Note = find_reg_note(I, REG_CALL_DECL, nullptr);
      tree Callee = Note && SYMBOL_REF_P(XEXP(Note, 0))
                        ? SYMBOL_REF_DECL(XEXP(Note, 0))
                        : nullptr;
#else
      tree Callee = get_call_fndecl(I);
#endif
      // REG_CALL_DECL is optional. The declaration can also appear on
      // the call address or in a target's indirect-call attributes.
      if (!Callee) {
        rtx Call = get_call_rtx_from(I);
        if (!Call)
          return false;
        subrtx_iterator::array_type Array;
        FOR_EACH_SUBRTX(It, Array, Call, ALL) {
          if (!*It || !SYMBOL_REF_P(*It))
            continue;
          tree Decl = SYMBOL_REF_DECL(*It);
          if (Decl && TREE_CODE(Decl) == FUNCTION_DECL) {
            Callee = Decl;
            break;
          }
        }
      }
      if (!Callee || !DECL_NAME(Callee))
        return false;
      const char *Name = IDENTIFIER_POINTER(DECL_NAME(Callee));
      return !strcmp(Name, "__stack_chk_fail") ||
             !strcmp(Name, "__stack_chk_fail_local");
    }
  }
  return false;
}

bool stackGuard(rtx_insn *I) {
  if (!crtl->stack_protect_guard)
    return false;
  auto *Target = safe_dyn_cast<rtx_code_label *>(JUMP_LABEL(I));
  return (Target && stackFailureAfter(Target)) || stackFailureAfter(I);
}

struct Origin {
  rtx Reg;
  const rtx_insn *Def;
};

class Dataflow {
  std::vector<Origin> Active;
  const rtx_insn *lookup(const_rtx Expr) const {
    for (auto O : Active)
      if (reg_overlap_mentioned_p(O.Reg, Expr))
        return O.Def;
    return nullptr;
  }

public:
  void clear() { Active.clear(); }

  const rtx_insn *step(const rtx_insn *I) {
    if (CALL_P(I) || JUMP_P(I) || asm_noperands(PATTERN(I)) >= 0) {
      clear();
      return nullptr;
    }
    const rtx_insn *Hit = nullptr;
    bool Access = false;
    if (!Active.empty()) {
      subrtx_iterator::array_type Array;
      FOR_EACH_SUBRTX(It, Array, PATTERN(I), NONCONST) {
        if (*It && MEM_P(*It)) {
          Access = true;
          if ((Hit = lookup(XEXP(*It, 0))))
            break;
        }
      }
    }
    // A selected value used as store data does not select the store address.
    rtx Set = single_set(I);
    const rtx_insn *Def = nullptr;
    if (selection(Set))
      Def = I;
    else if (Set && !Access && REG_P(SET_DEST(Set)))
      Def = lookup(SET_SRC(Set));
    Active.erase(std::remove_if(Active.begin(), Active.end(),
                                [&](Origin O) { return reg_set_p(O.Reg, I); }),
                 Active.end());
    if (Def)
      Active.push_back({SET_DEST(Set), Def});
    return Hit;
  }
};

const pass_data CodeData = {
    RTL_PASS, "ctgrep-code", OPTGROUP_NONE, TV_NONE, PROP_rtl, 0, 0, 0, 0};

struct CodePass : rtl_opt_pass {
  CodePass() : rtl_opt_pass(CodeData, g) {}
  unsigned execute(function *F) override {
    Traces.erase(DECL_UID(F->decl));
    auto *Code = new json::array();
    auto *Listing = new json::array();
    const bool Explain = std::getenv("CTGREP_EXPLAIN");
    Dataflow Flow;
    int Block = 0;
    // next_insn descends into RTL sequences, including MIPS branches
    // bundled with a delay slot. NEXT_INSN would skip over the bundle.
    for (auto *I = get_insns(); I; I = next_insn(I)) {
      if (LABEL_P(I) || BARRIER_P(I) ||
          (NOTE_P(I) && NOTE_KIND(I) == NOTE_INSN_BASIC_BLOCK)) {
        Flow.clear();
        ++Block;
      }
      if (!NONDEBUG_INSN_P(I))
        continue;
      const auto *Selected = Flow.step(I);
      const bool Branch = JUMP_P(I) && any_condjump_p(I);
      if (Explain) {
        auto *Item = new json::object();
        Item->set("block", new Integer(Block));
        Item->set("at", location(INSN_LOCATION(I)));
        Item->set("opcode", new json::string(opcode(I)));
        pretty_printer Printer;
        print_insn(&Printer, I, 1);
        std::string Text =
            std::string(opcode(I)) + "  " + pp_formatted_text(&Printer);
        Item->set("text", new json::string(Text.c_str()));
        Item->set("branch", new json::literal(Branch));
        Item->set("select", new json::literal(selection(single_set(I))));
        Listing->append(Item);
      }
      if (!Branch && !Selected)
        continue;
      auto *Decision = new json::object();
      Decision->set("at", location(INSN_LOCATION(I)));
      Decision->set("instruction", new json::string(opcode(I)));
      if (Branch)
        Decision->set("guard", new json::literal(stackGuard(I)));
      if (Selected) {
        auto *Origin = location(INSN_LOCATION(Selected));
        Origin->append(new json::string(opcode(Selected)));
        Decision->set("select", Origin);
      }
      Code->append(Decision);
    }
    json::object Event;
    Event.set("function", new json::string(symbol(F)));
    Event.set("code", Code);
    Event.set("listing", Listing);
    emit(Event);
    return 0;
  }
};

void finish(void *, void *) {
  json::object Event;
  Event.set("gcc", new Integer(GCCPLUGIN_VERSION_MAJOR));
  Event.set("bits", new Integer(POINTER_SIZE));
  emit(Event);
  if (fclose(Output))
    fatal_error(UNKNOWN_LOCATION, "cannot write CTgrep observations");
}
} // namespace

int plugin_init(plugin_name_args *Info, plugin_gcc_version *Version) {
  if (!plugin_default_version_check(Version, &gcc_version))
    return 1;
  const char *File = std::getenv("CTGREP_EVENTS");
  if (!File || !(Output = fopen(File, "w")))
    return 1;
  register_pass_info Early{new SourcePass(), "cfg", 1, PASS_POS_INSERT_AFTER};
  register_pass_info Late{new CodePass(), "final", 1, PASS_POS_INSERT_BEFORE};
  register_callback(Info->base_name, PLUGIN_PASS_MANAGER_SETUP, nullptr,
                    &Early);
  register_callback(Info->base_name, PLUGIN_PASS_MANAGER_SETUP, nullptr, &Late);
  if (std::getenv("CTGREP_TRACE"))
    register_callback(Info->base_name, PLUGIN_PASS_EXECUTION, beforePass,
                      nullptr);
  register_callback(Info->base_name, PLUGIN_FINISH_UNIT, finish, nullptr);
  return 0;
}
