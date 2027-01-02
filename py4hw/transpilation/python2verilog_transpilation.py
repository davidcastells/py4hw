# -*- coding: utf-8 -*-
"""
Created on Sun Apr  2 13:59:30 2023

@author: dcr
"""

from .. import *
from deprecated import deprecated

import ast
from .astutils import * 
import inspect

def startsWith(line, sub):
    if (line[0:len(sub)] == sub):
        return True
    else:
        return False
    
def strip(line):
    line = line.strip()
    
    while (startsWith(line, '\t')):
        # remove tabs
        line = line[1:]

    return line

class TranspilationException(Exception):
    pass


def safeUnparse(node, maxlen=120):
    try:
        s = ast.unparse(node)
    except Exception:
        s = f'<{type(node).__name__}>'
    return s if len(s) <= maxlen else s[:maxlen] + '...'

def addErrorNote(e, text):
    """Attach context to an exception. Works on Python 3.10+."""
    try:
        if hasattr(e, 'add_note'):                 # Python >= 3.11
            e.add_note(text)
        else:                                      # Python 3.10
            msg = ' '.join(str(a) for a in e.args)
            e.args = (msg + '\n' + text,)
    except Exception:
        pass    # never hide the original error because annotating failed

def tagSource(stmts):
    """Remember the source text/line of every Python statement."""
    for s in stmts:
        for n in ast.walk(s):
            if isinstance(n, ast.stmt):
                first = ast.unparse(n).splitlines()[0]   # 'if x:' for compound statements
                n._py_src = first
                n._py_line = getattr(n, 'lineno', '?')

def warn(msg, node=None):
    where = ''
    if node is not None:
        where = f' [python line {getattr(node, "lineno", "?")}: {safeUnparse(node)}]'
    print('WARNING: ' + msg + where)

class _NotConstant(Exception):
    """Raised internally when an expression is not a compile-time integer."""
    pass

class _Rename(ast.NodeTransformer):
    """Renames local names (str) or substitutes parameters by expressions (ast)."""
    def __init__(self, mapping):
        self.mapping = mapping

    def visit_Name(self, node):
        m = self.mapping.get(node.id)
        if m is None:
            return node
        if isinstance(m, str):
            return ast.copy_location(ast.Name(id=m, ctx=node.ctx), node)
        return ast.copy_location(copy.deepcopy(m), node)


class _CallExpander(ast.NodeTransformer):
    """Replaces helper calls inside an expression by their returned expression.
    Statements that the helper needs are collected in self.pre (they must be
    executed before the statement that contains the expression)."""
    def __init__(self, owner):
        self.owner = owner
        self.pre = []
        self.conditional = 0

    def visit_IfExp(self, node):
        node.test = self.visit(node.test)
        self.conditional += 1
        node.body = self.visit(node.body)
        node.orelse = self.visit(node.orelse)
        self.conditional -= 1
        return node

    def visit_BoolOp(self, node):
        node.values[0] = self.visit(node.values[0])
        self.conditional += 1
        node.values[1:] = [self.visit(v) for v in node.values[1:]]
        self.conditional -= 1
        return node

    def visit_Call(self, node):
        node = self.generic_visit(node)          # expand calls in the arguments first
        if not self.owner.isHelperCall(node):
            return node
        stmts, ret = self.owner.instantiate(node, want_value=True)
        if ret is None:
            raise TranspilationException(
                f'Helper method "{node.func.attr}" is used as a value but does '
                f'not end with a return statement')
        if stmts and self.conditional:
            raise TranspilationException(
                f'Helper method "{node.func.attr}" has statements and is called '
                f'in a conditional sub-expression (ternary / and / or): '
                f'"{safeUnparse(node)}". Call it in its own statement instead.')
        self.pre.extend(stmts)
        return ret

class InlineHelperMethods:
    """
    Inlines every call to a user-defined method of the object (self.helper(...))
    in clock()/propagate(), recursively.

    Supported helpers: positional/keyword/default parameters; a body made of
    ordinary statements; at most one `return <expr>` and only as the LAST
    statement. Not supported (clear error): *args/**kwargs, early returns,
    recursion.

      * statement call   self.helper(a)       -> helper body is spliced in
      * value call       x = self.helper(a)   -> body hoisted before the
                                                 statement, call replaced by the
                                                 returned expression
    Helper locals/parameters are renamed with a unique prefix.
    Methods decorated with @do_not_synthesize and framework methods defined in
    Logic (getParameterValue, ...) are left untouched.
    """
    MAX_DEPTH = 16
    FRAMEWORK_CALLS = ('getParameterValue', 'getParameter')

    def __init__(self, obj, getFunctionDef):
        self.obj = obj
        self.getFunctionDef = getFunctionDef
        self.counter = 0
        self.stack = []

    # ---- recognition ------------------------------------------------------
    def isHelperCall(self, call):
        f = call.func
        if not isSelfAttribute(f) or f.attr in self.FRAMEWORK_CALLS:
            return False
        name = f.attr
        for cls in type(self.obj).__mro__:
            if name in vars(cls):
                owner, member = cls, vars(cls)[name]
                break
        else:
            return False                              # instance attribute, not a method
        if owner is Logic or issubclass(Logic, owner):
            return False                              # framework method
        if not inspect.isfunction(member):
            return False
        return not getattr(member, '_do_not_synthesize', False)

    def hasHelperCall(self, node):
        return any(isinstance(n, ast.Call) and self.isHelperCall(n)
                   for n in ast.walk(node))

    # ---- traversal ----------------------------------------------------------
    def process(self, fd):
        fd.body = self.block(fd.body)
        return ast.fix_missing_locations(fd)

    def block(self, stmts):
        out = []
        for s in stmts:
            out.extend(self.stmt(s))
        return out

    def expr(self, node, pre):
        ex = _CallExpander(self)
        node = ex.visit(node)
        pre.extend(ex.pre)
        return node

    def stmt(self, s):
        # self.helper(...) as a statement: splice the body
        if (isinstance(s, ast.Expr) and isinstance(s.value, ast.Call)
                and self.isHelperCall(s.value)):
            ex = _CallExpander(self)
            call = ex.generic_visit(s.value)
            stmts, _ = self.instantiate(call, want_value=False)
            return ex.pre + stmts

        pre = []
        if isinstance(s, ast.Match):
            s.subject = self.expr(s.subject, pre)
            for c in s.cases:
                if c.guard is not None and self.hasHelperCall(c.guard):
                    raise TranspilationException(
                        'Helper method calls are not supported in a case guard')
                c.body = self.block(c.body)
            return pre + [s]

        compound = isinstance(s, (ast.For, ast.AsyncFor, ast.While,
                                  ast.With, ast.AsyncWith, ast.Try))
        for field, value in list(ast.iter_fields(s)):
            if isinstance(value, ast.expr):
                if compound:
                    if self.hasHelperCall(value):
                        raise TranspilationException(
                            f'Helper method calls are not supported in the header '
                            f'of "{type(s).__name__}": {safeUnparse(value)}')
                else:
                    setattr(s, field, self.expr(value, pre))
            elif field in ('body', 'orelse', 'finalbody') and isinstance(value, list):
                setattr(s, field, self.block(value))
        return pre + [s]

    # ---- one call -----------------------------------------------------------
    def _bind(self, name, fd, call):
        a = fd.args
        if a.vararg or a.kwarg or a.kwonlyargs:
            raise TranspilationException(
                f'Helper method "{name}": *args, **kwargs and keyword-only '
                f'parameters are not supported')
        allp = [p.arg for p in a.posonlyargs + a.args]
        if not allp or allp[0] != 'self':
            raise TranspilationException(f'Helper method "{name}" must take self')
        params = allp[1:]
        defaults = dict(zip(allp[len(allp) - len(a.defaults):], a.defaults))

        bound = {}
        if len(call.args) > len(params):
            raise TranspilationException(f'Too many arguments in call to "{name}"')
        for p, v in zip(params, call.args):
            if isinstance(v, ast.Starred):
                raise TranspilationException(f'Starred argument in call to "{name}"')
            bound[p] = v
        for kw in call.keywords:
            if kw.arg is None or kw.arg not in params or kw.arg in bound:
                raise TranspilationException(
                    f'Invalid keyword argument "{kw.arg}" in call to "{name}"')
            bound[kw.arg] = kw.value
        for p in params:
            if p not in bound:
                if p not in defaults:
                    raise TranspilationException(
                        f'Missing argument "{p}" in call to "{name}"')
                bound[p] = copy.deepcopy(defaults[p])
        return params, bound

    def instantiate(self, call, want_value):
        """Returns (statements, returned_expression_or_None)."""
        name = call.func.attr
        if name in self.stack:
            raise TranspilationException(
                'Recursive helper methods cannot be inlined: ' +
                ' -> '.join(self.stack + [name]))
        if len(self.stack) >= self.MAX_DEPTH:
            raise TranspilationException(
                f'Helper method nesting deeper than {self.MAX_DEPTH}')

        fd = self.getFunctionDef(name)          # fresh copy
        body = list(fd.body)
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            body = body[1:]                      # docstring
        ret_expr = None
        if body and isinstance(body[-1], ast.Return):
            ret_expr = body[-1].value
            body = body[:-1]
        for st in body:
            for n in ast.walk(st):
                if isinstance(n, ast.Return):
                    raise TranspilationException(
                        f'Helper method "{name}": return is only supported as '
                        f'the last statement of the method')

        params, bound = self._bind(name, fd, call)
        stored = {n.id for st in body for n in ast.walk(st)
                  if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        self.counter += 1
        prefix = f'_{name}{self.counter}_'

        expr_only = (not body) and ret_expr is not None
        mapping, binding = {}, []
        for p in params:
            arg = bound[p]
            if p in stored or not (expr_only or isinstance(arg, ast.Constant)):
                new = prefix + p                 # evaluate the argument once
                mapping[p] = new
                binding.append(ast.Assign(
                    targets=[ast.Name(id=new, ctx=ast.Store())], value=arg))
            else:
                mapping[p] = arg                 # substitute
        for n in stored - set(params):
            mapping[n] = prefix + n

        renamer = _Rename(mapping)
        body = [renamer.visit(st) for st in body]
        ret_expr = renamer.visit(ret_expr) if ret_expr is not None else None

        self.stack.append(name)
        try:
            stmts = binding + self.block(body)
            ret = None
            if ret_expr is not None and want_value:
                pre = []
                ret = self.expr(ret_expr, pre)
                stmts += pre
        finally:
            self.stack.pop()

        if stmts and ret is not None:
            # hoisted code: freeze the returned value so that later hoisted
            # statements of the same expression cannot change it
            tmp = prefix + 'ret'
            stmts.append(ast.Assign(targets=[ast.Name(id=tmp, ctx=ast.Store())],
                                    value=ret))
            ret = ast.Name(id=tmp, ctx=ast.Load())
        return stmts, ret


# -----------------------------------------------------------------------------
# Phase 1: classify attributes
# -----------------------------------------------------------------------------
class Classification:
    """Result of phase 1 (+ initial values from phase 2)."""
    def __init__(self, ports, constants, state, localNames):
        self.ports = ports              # [port name]           (from the live object)
        self.constants = constants      # {name: int}           (read-only attributes)
        self.state = state              # {name: initial value} (written attributes)
        self.locals = localNames        # [local variable name] (plain names in clock())

    def setInitialValues(self, values):
        self.state = dict(values)

    def declarations(self):
        return ([VerilogVariableDeclaration(n, 'integer') for n in self.state] +
                [VerilogVariableDeclaration(n, 'integer') for n in self.locals])

    def initialAssignments(self):
        return [VerilogVariableAssignment(VerilogVariable(n, 'integer'),
                                          VerilogConstant(v))
                for n, v in self.state.items()]



class AttributeUsage(ast.NodeVisitor):
    """
    Phase 1. Walks clock()/propagate() (after helper inlining, dictionary-port
    resolution and alias inlining) and classifies every `self.<name>`:

        port      name of an object port (taken from obj.inPorts/outPorts)
        state     attribute that is written            (needs an initial value)
        constant  attribute that is only read          (value from the live object)
        local     plain Python name assigned in the method

    Rejected with a TranspilationException: non-integer attributes (lists,
    dicts, objects...), indexed reads/writes on attributes, method calls on
    attributes other than get/put/prepare, unresolved self.method() calls,
    assignments to ports, undefined names, local/port/state name clashes.
    """
    WIRE_METHODS = ('get', 'put', 'prepare')
    FRAMEWORK_CALLS = ('getParameterValue', 'getParameter')

    def __init__(self, obj):
        self.obj = obj
        self.ports = [p.name for p in list(obj.inPorts.values()) + list(obj.outPorts.values()) + list(obj.inOutPorts.values())]
        self.written, self.read = {}, {}
        self.assigned, self.loaded = {}, {}

    def analyze(self, node):
        self.visit(node)

        portset = set(self.ports)
        for name in self.written:
            if name in portset:
                raise TranspilationException(
                    f'self.{name} is a port: write it with put()/prepare(), '
                    f'not with an assignment')

        state = {}
        for name in self.written:
            self._integerValue(name, required=False)
            state[name] = None

        constants = {}
        for name in self.read:
            if name in portset or name in self.written:
                continue
            constants[name] = self._integerValue(name, required=True)

        for name, n in self.loaded.items():
            if name not in self.assigned:
                raise TranspilationException(
                    f'Name "{name}" is used but never assigned in the method '
                    f'(only self.<attribute> and local variables are supported)')

        clash = set(self.assigned) & (portset | set(state))
        if clash:
            raise TranspilationException(
                f'Local variable(s) {sorted(clash)} have the same name as a port '
                f'or state attribute; rename the local variable')

        return Classification(list(self.ports), constants, state, list(self.assigned))

    def _integerValue(self, name, required):
        import numbers
        if not hasattr(self.obj, name):
            if required:
                raise TranspilationException(
                    f'self.{name} is read but the object has no such attribute')
            return None
        v = getattr(self.obj, name)
        if isinstance(v, numbers.Integral):
            return int(v)
        raise TranspilationException(
            f'self.{name} is a {type(v).__name__}: only integer attributes are '
            f'supported (containers such as list, dict, tuple or objects are not)')

    # ---- stores -------------------------------------------------------------
    def _store(self, target):
        if isinstance(target, (ast.Tuple, ast.List)):
            for t in target.elts:
                self._store(t)
        elif isinstance(target, ast.Starred):
            self._store(target.value)
        elif isinstance(target, ast.Name):
            self.assigned[target.id] = target
        elif isSelfAttribute(target):
            self.written[target.attr] = target
        else:
            raise TranspilationException(
                f'Unsupported assignment target "{safeUnparse(target)}": only '
                f'local names and self.<attribute> are supported (writes into '
                f'containers/memories are not)')

    def visit_Assign(self, node):
        self.visit(node.value)
        for t in node.targets:
            self._store(t)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self.visit(node.value)
        self._store(node.target)

    def visit_AugAssign(self, node):
        self.visit(node.value)
        if isSelfAttribute(node.target):
            self.read.setdefault(node.target.attr, node.target)
        elif isinstance(node.target, ast.Name):
            self.loaded.setdefault(node.target.id, node.target)
        self._store(node.target)

    # ---- reads --------------------------------------------------------------
    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Store):
            self.assigned[node.id] = node
        else:
            self.loaded.setdefault(node.id, node)

    def visit_Attribute(self, node):
        if isSelfAttribute(node):
            if isinstance(node.ctx, ast.Store):
                self.written[node.attr] = node
            else:
                self.read.setdefault(node.attr, node)
            return
        raise TranspilationException(
            f'Unsupported reference "{safeUnparse(node)}": only self.<attribute> '
            f'is supported. Store external values in an attribute in the constructor.')

    def _unsupportedLiteral(self, node, kind):
        hint = ''
        if isinstance(node, ast.Tuple) and len(node.elts) == 1:
            hint = (' A trailing comma creates a one-element tuple '
                    '(x = a.get(), is a tuple): remove the comma.')
        raise TranspilationException(
            f'{kind} expression "{safeUnparse(node)}" is not supported: only '
            f'integer values can be transpiled.{hint}')

    def visit_Tuple(self, node):
        if isinstance(node.ctx, ast.Store):      # e.g. for-loop targets
            return self.generic_visit(node)
        self._unsupportedLiteral(node, 'Tuple')

    def visit_List(self, node):
        if isinstance(node.ctx, ast.Store):
            return self.generic_visit(node)
        self._unsupportedLiteral(node, 'List')

    def visit_Set(self, node):
        self._unsupportedLiteral(node, 'Set')

    def visit_Dict(self, node):
        self._unsupportedLiteral(node, 'Dict')

    def visit_Subscript(self, node):
        if isSelfAttribute(node.value):
            raise TranspilationException(
                f'Indexed access "{safeUnparse(node)}": containers are not supported')
        self.generic_visit(node)

    def visit_Call(self, node):
        f = node.func
        if isinstance(f, ast.Attribute):
            if isSelfAttribute(f):                         # self.method(...)
                if f.attr not in self.FRAMEWORK_CALLS:
                    raise TranspilationException(
                        f'Call to self.{f.attr}(...) cannot be inlined or '
                        f'transpiled: "{safeUnparse(node)}"')
            elif isSelfAttribute(f.value):                 # self.x.method(...)
                if f.attr not in self.WIRE_METHODS:
                    raise TranspilationException(
                        f'Unsupported method call "{safeUnparse(node)}": only '
                        f'get/put/prepare on ports are supported')
                if f.value.attr not in self.ports:
                    raise TranspilationException(
                        f'self.{f.value.attr} is not a port of the object '
                        f'("{safeUnparse(node)}")')
            # other forms (a.get()) are diagnosed by ReplaceWireCalls
        elif not isinstance(f, ast.Name):
            self.visit(f)
        for a in node.args:
            self.visit(a)
        for k in node.keywords:
            self.visit(k.value)


# -----------------------------------------------------------------------------
# Phase 2: initial values of state variables
# -----------------------------------------------------------------------------
class InitialValueExtractor:
    """
    Phase 2. Reads the constructor and returns {state name: initial integer}.

    The right-hand side of every assignment to a state attribute must be
        * an integer (or bool) literal, optionally with a unary sign, or
        * self.<name> where <name> is a constant: any integer attribute that
          is not a port and that clock()/propagate() never writes (whether or
          not it reads it). Its value is taken from the live object.
    Nothing else is evaluated: no locals, no constructor parameters, no
    expressions, no calls. Assignments inside if/for/while/try/unpacking that
    touch a state attribute are rejected as well.
    """

    def __init__(self, obj, classification, behaviour='clock'):
        self.obj = obj
        self.c = classification
        self.behaviour = behaviour

    def extract(self, init_fd):
        values = {}
        for stmt in init_fd.body:
            self._statement(stmt, values)

        missing = [s for s in self.c.state if s not in values]
        if missing:
            raise TranspilationException(
                f'No initial value found in the constructor for state '
                f'variable(s) {missing} (written in {self.behaviour}()). Assign '
                f'them at the top level of __init__ with a literal or a '
                f'constant attribute, e.g. self.{missing[0]} = 0')
        return {s: values[s] for s in self.c.state}

    def _resolve(self, node):
        import numbers
        if (isinstance(node, ast.UnaryOp)
                and isinstance(node.op, (ast.USub, ast.UAdd))
                and isinstance(node.operand, ast.Constant)):
            v = self._resolve(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (bool, int)):
                return int(node.value)
            raise _NotConstant(f'{type(node.value).__name__} literal is not an integer')
        if isSelfAttribute(node):
            name = node.attr
            if name in self.c.state:
                raise _NotConstant(f'self.{name} is a state variable, not a constant')
            if name in self.c.ports:
                raise _NotConstant(f'self.{name} is a port, not a constant')
            # Not written in clock()/propagate(): a constant by definition,
            # whether or not it is read there. Its live value is the value
            # given in the constructor.
            if name in self.c.constants:
                return self.c.constants[name]
            if not hasattr(self.obj, name):
                raise _NotConstant(f'self.{name} does not exist in the object')
            live = getattr(self.obj, name)
            if isinstance(live, numbers.Integral):
                return int(live)
            raise _NotConstant(
                f'self.{name} is a {type(live).__name__}: only integer constants '
                f'are supported')
        raise _NotConstant(
            f'"{safeUnparse(node)}" is neither an integer literal nor a constant attribute')

    def _forbidState(self, node):
        for n in ast.walk(node):
            if (isinstance(n, ast.Attribute) and isSelfAttribute(n)
                    and isinstance(n.ctx, ast.Store) and n.attr in self.c.state):
                raise TranspilationException(
                    f'State variable self.{n.attr} is assigned in a construct '
                    f'that is not a plain top-level assignment (if/for/while/try/'
                    f'unpacking): "{safeUnparse(node)}". Assign its initial value '
                    f'with a literal or constant attribute at the top level.')

    def _statement(self, stmt, values):
        if isinstance(stmt, ast.Assign):
            for t in stmt.targets:
                self._assign(t, stmt.value, values, stmt)
        elif isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                self._assign(stmt.target, stmt.value, values, stmt)
        elif isinstance(stmt, (ast.Expr, ast.Pass, ast.Import, ast.ImportFrom)):
            pass          # super().__init__(...), self.addIn(...), docstrings
        else:             # AugAssign, If, For, While, Try, ...
            self._forbidState(stmt)

    def _assign(self, target, value, values, stmt):
        if isinstance(target, (ast.Tuple, ast.List)):
            if (isinstance(value, (ast.Tuple, ast.List))
                    and len(value.elts) == len(target.elts)
                    and not any(isinstance(e, ast.Starred)
                                for e in target.elts + value.elts)):
                for t, v in zip(target.elts, value.elts):
                    self._assign(t, v, values, stmt)
            else:
                self._forbidState(target)
            return
        if not (isSelfAttribute(target) and target.attr in self.c.state):
            return                    # locals, ports, constants: nothing to do
        try:
            values[target.attr] = self._resolve(value)
        except _NotConstant as e:
            raise TranspilationException(
                f'Cannot determine the initial value of state variable '
                f'self.{target.attr}: {e}\n'
                f'  in the constructor: "{safeUnparse(stmt)}"\n'
                f'  Initial values must be integer literals or integer '
                f'attributes never written in {self.behaviour}().')



# -----------------------------------------------------------------------------
# Phase 3: replace names/attributes using the classification
# -----------------------------------------------------------------------------
   
class TracedTransformer(ast.NodeTransformer):
    """Base class for all passes: adds the offending Python statement to errors."""
    def visit(self, node):
        try:
            result = super().visit(node)
        except Exception as e:
            src = getattr(node, '_py_src', None)
            if src is not None and not getattr(e, '_py_located', False):
                try:
                    e._py_located = True
                except Exception:
                    pass
                addErrorNote(e, f'  -> in pass {type(self).__name__}, '
                                f'python line {getattr(node, "_py_line", "?")}:\n'
                                f'       {src}')
            raise

        # Verilog* replacement nodes inherit the tag of the node they replace
        src = getattr(node, '_py_src', None)
        if (src is not None and isinstance(result, ast.AST) and result is not node
                and getattr(result, '_py_src', None) is None):
            result._py_src = src
            result._py_line = getattr(node, '_py_line', None)
        return result

class ReplaceWiresAndVariables(TracedTransformer):
    """
    port      -> VerilogWire
    state     -> VerilogVariable
    constant  -> VerilogConstant (inlined)
    local     -> VerilogVariable
    anything else is an error (no more silent creation of 'integer' variables).
    """
    def __init__(self, classification):
        super().__init__()
        self.c = classification
        self.ports = set(classification.ports)

    def visit_Name(self, node):
        if node.id in self.c.locals:
            return VerilogVariable(node.id, 'integer')
        raise TranspilationException(
            f'Unsupported name "{node.id}" (unknown variable or unsupported call)')

    def visit_Attribute(self, node):
        if not isSelfAttribute(node):
            raise TranspilationException(
                f'Unsupported reference "{safeUnparse(node)}"')
        name = node.attr
        if name in self.ports:
            return VerilogWire(name)
        if name in self.c.state:
            return VerilogVariable(name, 'integer')
        if name in self.c.constants:
            return VerilogConstant(self.c.constants[name])
        raise TranspilationException(
            f'self.{name} was not classified as port, state or constant')
 
    
def createVerilogBody(node, slist=''):
    # the Module node contains a body, that contains a list, containting
    # a function definition with a body
    assert(isinstance(node, list))
    tagSource(node)
    
    # AST visitors can not deal directly with list, we wrap them in 
    # a dummy verilog body object
    var = VerilogDeclarations()
    init = VerilogInitial()
    process = VerilogProcess(node, slist)
    return VerilogBody(var, init, process)
    
class Python2VerilogTranspiler:

    def __init__(self, obj:Logic, ast_tree:ast.AST):
        self.obj = obj
        self.ast_tree = ast_tree
        self.signals = {}
        self.indent = 0

    def getIndent(self):
        return ' ' * (self.indent * 4)


    _last_src = None     # last python statement seen while generating verilog

    def getFunctionDef(self, name):
        """Fresh copy of the FunctionDef of a method of the object."""
        import copy
        if self.ast_tree is None:
            fd = getMethodASTInspectingLiveObject(self.obj, name)
        else:
            fd = next(n for n in self.ast_tree.body
                      if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                      and n.name == name)
        assert isinstance(fd, (ast.FunctionDef, ast.AsyncFunctionDef)), \
            f'cannot get the source of method {name}'
        return copy.deepcopy(fd)
    
    def _prepareBehaviour(self, method):
        """clock()/propagate() with simulation-only code removed, helper methods
        inlined and dictionary ports resolved."""
        fd = self.getFunctionDef(method)
        fd = RemoveDoNotSynthesize(self.obj).process(fd)
        fd = InlineHelperMethods(self.obj, self.getFunctionDef).process(fd)
        fd = RemoveDoNotSynthesize(self.obj).process(fd)      # inside inlined bodies
        fd = ResolveDictionaryPorts(self.obj).visit(fd)
        return fd

    def transpileCombinational(self):
        return self._guarded(self._transpileCombinational)

    def transpileSequential(self):
        return self._guarded(self._transpileSequential)

    def _guarded(self, fn):
        Python2VerilogTranspiler._last_src = None
        try:
            return fn()
        except Exception as e:
            cls = type(self.obj)
            try:
                fname = inspect.getsourcefile(cls)
            except Exception:
                fname = '?'
            addErrorNote(e, f'  -> while transpiling {self.obj.getFullPath()} '
                            f'(class {cls.__name__}, file {fname})')
            raise
            

    def _transpileCombinational(self):
        fd = self._prepareBehaviour('propagate')
        node = createVerilogBody(fd.body, '*')
        assert isinstance(node, ast.AST)

        node = RemovePrints().visit(node)
        node = RemoveAssert().visit(node)
        node = InlineWireAliases(self.obj).visit(node)
        node = ReplaceWidthCalls(self.obj).visit(node)

        # phase 1 (phase 2 is not needed: combinational logic has no state)
        classification = AttributeUsage(self.obj).analyze(node)
        if classification.state:
            raise TranspilationException(
                f'propagate() writes attribute(s) {list(classification.state)}: '
                f'combinational logic cannot have state')

        # phase 3
        node = ReplaceIf().visit(node)
        node = ReplaceParameterCalls().visit(node)
        node = ReplaceWireCalls().visit(node)
        node = ReplaceExpr().visit(node)
        node = ReplaceOperators().visit(node)
        node = ReplaceOperators().visit(node)    # repeat to handle Compare

        wiresAndVars = ReplaceWiresAndVariables(classification)
        node = wiresAndVars.visit(node)
        node = ReplaceConstant().visit(node)
        node = ReplaceAssign().visit(node)

        node.wires.wires = [] # [VerilogWire(p) for p in classification.ports]
        node.wires.variables = classification.declarations()
        return node


    def getMethodAST(self, method_name):
        if (self.ast_tree is None):
            tree = getMethodASTInspectingLiveObject(self.obj, method_name)
        else:
            tree= next(node for node in self.ast_tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == method_name)
            tree = tree.body
        
        return tree
        
    def _transpileSequential(self):
        fd = self._prepareBehaviour('clock')
        clkname = getObjectClockDriver(self.obj).name
        node = createVerilogBody(fd.body, 'posedge {}'.format(clkname))
        assert isinstance(node, ast.AST)

        node = RemovePrints().visit(node)
        node = RemoveAssert().visit(node)
        node = InlineWireAliases(self.obj).visit(node)
        node = ReplaceWidthCalls(self.obj).visit(node)

        # phase 1: classify attributes from the use in clock()
        classification = AttributeUsage(self.obj).analyze(node)

        # phase 2: initial values of the state from the constructor
        initial = InitialValueExtractor(self.obj, classification, 'clock') \
            .extract(self.getFunctionDef('__init__'))
        classification.setInitialValues(initial)
        init_body = classification.initialAssignments()

        if hasattr(self.obj, 'initial'):
            # Add the initialization done at the initial method
            module = self.getMethodAST('initial')
            initnode = getBody(module)

            initnode = ReplaceParameterCalls().visit(initnode)
            initnode = ReplaceWireCalls().visit(initnode)
            initnode = ReplaceExpr().visit(initnode)
            initnode = ReplaceOperators().visit(initnode)
            initnode = ReplaceConstant().visit(initnode)
            init_body.extend(initnode.process.body)

        node.init.body = init_body

        # phase 3: transpile
        node = ReplaceMatch().visit(node)
        node = ReplaceIf().visit(node)
        node = ReplaceParameterCalls().visit(node)
        node = ReplaceWireCalls().visit(node)

        node = PropagateConstants().process(node)

        node = ReplaceExpr().visit(node)
        node = ReplaceOperators().visit(node)
        node = ReplaceOperators().visit(node)    # repeat to handle Compare
        node = ReplaceOperators().visit(node)

        wiresAndVars = ReplaceWiresAndVariables(classification)
        node = wiresAndVars.visit(node)
        node = ReplaceConstant().visit(node)
        node = ReplaceAssign().visit(node)
        node = ReplaceIfExp().visit(node)
        node = ReplaceDocStrings().visit(node)

        node.wires.wires =[] # [VerilogWire(p) for p in classification.ports]
        node.wires.variables = classification.declarations()
        return node
        
    @staticmethod
    def toVerilog(node):
        '''
        Tranlates to Verilog a node by calling its toVerilog method
        For lists, in invokes the same method to the elements of the list

        Parameters
        ----------
        node : TYPE
            DESCRIPTION.

        Returns
        -------
        toV : TYPE
            DESCRIPTION.

        '''
        #print('transpiling', type(node))

        if (isinstance(node, list)):
            str = ''
            for item in node:
                str += Python2VerilogTranspiler.toVerilog(item)
            return str
        
        if not(hasattr(node, 'toVerilog')):
            raise TranspilationException('No toVerilog for', type(node), node)
        else:
            toV = getattr(node, 'toVerilog')
            return toV()

    def format(self, str):
        lines = str.split('\n')
        indent = 0
        ret = ''
        
        for line in lines:
            line = strip(line)
            
            if (startsWith(line, 'end')):
                indent -= 1
                #print('end->indent: ', indent)
                
            sindent = ''
            if (indent > 0):
                sindent = ' ' * (indent * 4)
                #print('len indent:', len(sindent))
                #ret += '{:02}-'.format(indent)  + sindent
                
            if (startsWith(line, 'begin')):
                indent += 1
                #print('begin->indent: ', indent)
                
            if (len(line) > 0):
                ret += sindent  + line + '\n'
        
        return ret
    
    @deprecated
    def getExtraDeclarations(self):
        from py4hw.rtl_generation import getValidVerilogName

        str = ""
        
        portNames = []
        
        
        for inp in self.obj.inPorts:
            portNames.append(getValidVerilogName(inp.name))

        for outp in self.obj.outPorts:
            portNames.append(getValidVerilogName(outp.name))        
        
        #print('SIGNALS:', self.signals)
        #print('PORT NAMES:', portNames)

        extra = [x for x in self.signals if x not in portNames]
        
        # @todo we should analyze the number of possible values of 
        # extra signals to decide their width. By now we consider a worst
        # case scenario with extra signals all requiring a maximum of 8 bits
        # this will be simplyfied during synthesis if less bits are required
        # but it will cause a BUG if the required bits are higher
        for sig in extra:
            str += "reg [7:0] " + sig + " = 0;\n" 
            
        return str
    
    
    
class PropagateConstants(TracedTransformer):
    # Propagate constants.
    # Meaning that operations between constants are collapsed, and calls to functions
    # with constant arguments are evaluated
    def process(self, node):
        
        self.anyChange = True
        
        while (self.anyChange):
            self.anyChange = False
            node = self.visit(node)
            
        return node
    
    def has_constant_args(self, call_node):
        """Checks if an ast.Call node has all constant arguments."""

        # Determine supported constant node types based on Python version
        if hasattr(ast, "Constant"):
            constant_nodes = (ast.Constant,)
        else:
            constant_nodes = (ast.Num, ast.Str, ast.Bytes, ast.NameConstant)
        
        for arg in call_node.args:
            if not isinstance(arg, constant_nodes):
                return False
            
        for keyword in call_node.keywords:
            if not isinstance(keyword.value, constant_nodes):
                return False
                
        return True

    def visit_Call(self, node):
        from py4hw.rtl_generation import getAstName

        attr = getAstName(node.func)
        
        if (self.has_constant_args(node)):
            import astunparse
            #print(astunparse.unparse(node), eval(astunparse.unparse(node)))
            return VerilogConstant(eval(astunparse.unparse(node)))
        
        #print('checking call', attr)
        #if (attr == 'print'):
        #    # remove prints
        #    return VerilogComment('print removed')
        #
        #node = ast.NodeTransformer.generic_visit(self, node)
        
        return node 
    
class ReplaceIf(TracedTransformer):
    # Transforms Python If into Verilog If
    
    def __init__(self):
        super().__init__()
        self.inCall = False
        
    def visit_If(self, node):
        condition = self.visit(node.test)
        
        positive = [self.visit(stmt) for stmt in node.body]
        negative = [self.visit(stmt) for stmt in node.orelse]
        
        node2 = VerilogIf(condition, positive, negative)

        #node2 = ast.NodeTransformer.generic_visit(self, node2)
        return node2
        
    def visit_Call(self, node):
        self.inCall = True
        transformed_node = self.generic_visit(node)
        self.inCall = False
        return transformed_node
    
    def visit_IfExp(self, node):
        if (self.inCall):
            raise TranspilationException('Ternary "if" inside a call not supported')
            
        """Transforms Python ternary if-expressions into VerilogIf"""
        condition = self.visit(node.test)
        positive = [self.visit(node.body)]  # Wrap in list to match VerilogIf structure
        negative = [self.visit(node.orelse)]
        return VerilogIf(condition, positive, negative)

class ReplaceMatch(TracedTransformer):
    """Transforms Python match/case into VerilogCase."""

    def visit_Match(self, node):
        # Visit the subject expression
        subject = self.visit(node.subject)

        cases = []
        default_body = None

        for c in node.cases:
            # Visit the body first
            body = [self.visit(stmt) for stmt in c.body]

            # Handle default: match _
            if isinstance(c.pattern, ast.MatchAs) and c.pattern.name is None:
                default_body = body
                continue

            # Handle constant value matches
            if isinstance(c.pattern, ast.MatchValue):
                value = self.visit(c.pattern.value)
                # Optional guard
                if c.guard:
                    # In Verilog, this could be an 'if' inside the case body or ignored
                    # depending on your semantics
                    guard_expr = self.visit(c.guard)
                    body = [VerilogIf(guard_expr, body, [])]
                cases.append(VerilogCaseItem(value, body))
            else:
                # Unsupported pattern type — could raise or skip
                raise NotImplementedError(f"Unsupported match pattern: {ast.dump(c.pattern)}")

        return VerilogCase(subject, cases, default_body)


class _SubstituteAliases(TracedTransformer):
    def __init__(self, aliases):
        self.aliases = aliases

    def visit_Name(self, node):
        import copy
        if isinstance(node.ctx, ast.Load) and node.id in self.aliases:
            return copy.deepcopy(self.aliases[node.id])
        return node


class InlineWireAliases(TracedTransformer):
    """
    Removes temporaries such as
        a = self.a.get()
        n = self.n
        w = self.a.getWidth()
    and substitutes their value where they are used. Only names assigned
    exactly once are inlined.
    """
    def __init__(self, obj):
        self.obj = obj


    def visit_VerilogProcess(self, node):
        node.body = self.process(node.body)
        return node

    def process(self, stmts):
        stored_names = {}
        self.stored_attrs = set()

        for s in stmts:
            for n in ast.walk(s):
                if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                    stored_names[n.id] = stored_names.get(n.id, 0) + 1
                elif isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store):
                    self.stored_attrs.add(n.attr)

        aliases = {}
        out = []
        for s in stmts:
            s = _SubstituteAliases(aliases).visit(s)

            if (isinstance(s, ast.Assign)
                    and len(s.targets) == 1
                    and isinstance(s.targets[0], ast.Name)
                    and stored_names[s.targets[0].id] == 1
                    and self.isAlias(s.value)):
                aliases[s.targets[0].id] = s.value
                continue  # drop the assignment

            out.append(s)
        return out

    def isAlias(self, v):
        if isinstance(v, ast.Constant):
            return True
        # self.x.get() / self.x.getWidth()
        if (isinstance(v, ast.Call) and not v.args and not v.keywords
                and isinstance(v.func, ast.Attribute)):
            return v.func.attr in ('get', 'getWidth')
        # self.n where n is a constructor constant that is never modified
        if (isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name)
                and v.value.id == 'self'):
            return (v.attr not in self.stored_attrs
                    and isinstance(getattr(self.obj, v.attr, None), (int, bool)))
        return False
    
class ReplaceWidthCalls(TracedTransformer):
    """
    Replaces <wire>.getWidth() with the integer width of the wire,
    resolved against the live object (e.g. self.a.getWidth() -> 8)
    """
    def __init__(self, obj):
        super().__init__()
        self.obj = obj

    def resolve(self, node):
        if isinstance(node, ast.Name) and node.id == 'self':
            return self.obj
        if isinstance(node, ast.Attribute):
            return getattr(self.resolve(node.value), node.attr)
        raise TranspilationException(
            f'Cannot resolve "{ast.unparse(node)}" to compute its width')

    def visit_Call(self, node):
        node = self.generic_visit(node)

        if (isinstance(node.func, ast.Attribute)
                and node.func.attr == 'getWidth'
                and not node.args and not node.keywords):
            try:
                wire = self.resolve(node.func.value)
                return ast.Constant(value=int(wire.getWidth()))
            except AttributeError as e:
                raise TranspilationException(
                    f'Cannot compute width of "{ast.unparse(node.func.value)}": {e}')

        return node
    
class RemoveDoNotSynthesize(TracedTransformer):
    """
    Removes simulation-only code marked with @do_not_synthesize:

      * nested definitions inside clock()/propagate():
            @py4hw.do_not_synthesize
            def debug_retire(): ...
        and the statements that call them:  debug_retire()
      * methods of the object:  self.dump()  (decorated in the class)

    Names are collected first, so the order of definition and call
    does not matter.
    """
    def __init__(self, obj):
        super().__init__()
        self.obj = obj
        self.skipped = set()

    @staticmethod
    def isMarker(dec):
        if isinstance(dec, ast.Call):          # @do_not_synthesize()
            dec = dec.func
        if isinstance(dec, ast.Name):
            return dec.id == 'do_not_synthesize'
        if isinstance(dec, ast.Attribute):     # @py4hw.do_not_synthesize
            return dec.attr == 'do_not_synthesize'
        return False

    def process(self, tree):
        for n in ast.walk(tree):
            if (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and any(self.isMarker(d) for d in n.decorator_list)):
                self.skipped.add(n.name)
        return self.visit(tree)

    def isSkippedCall(self, call):
        f = call.func
        if isinstance(f, ast.Name):
            return f.id in self.skipped
        if isSelfAttribute(f):                  # self.method()
            return getattr(getattr(self.obj, f.attr, None),
                           '_do_not_synthesize', False)
        return False

    def visit_FunctionDef(self, node):
        if any(self.isMarker(d) for d in node.decorator_list):
            return None                         # remove the definition
        return self.generic_visit(node)         # e.g. clock() itself

    def visit_Expr(self, node):
        if isinstance(node.value, ast.Call) and self.isSkippedCall(node.value):
            return VerilogComment('do_not_synthesize: call removed')
        return self.generic_visit(node)

    def visit_Call(self, node):
        # only reached when the call is not a statement on its own
        if self.isSkippedCall(node):
            raise TranspilationException(
                f'"{ast.unparse(node)}" is marked @do_not_synthesize, '
                f'so it can only be used as a statement, not inside an expression')
        return self.generic_visit(node)
    
class RemovePrints(TracedTransformer):
        
    def visit_Call(self, node):
        from py4hw.rtl_generation import getAstName

        attr = getAstName(node.func)
        
        #print('checking call', attr)
        if (attr == 'print'):
            # remove prints
            return VerilogComment('print removed')
        
        node = ast.NodeTransformer.generic_visit(self, node)
        
        return node

class RemoveAssert(TracedTransformer):
        
    def visit_Assert(self, node):
        from py4hw.rtl_generation import getAstName

        # remove asserts
        return VerilogComment('assert removed')
        
class ReplaceDocStrings(TracedTransformer):
    
    def visit_VerilogProcess(self, node):
        newbody = []
        
        for obj in node.body:
            if (isinstance(obj, VerilogConstant)):
                obj = VerilogComment(obj.value)
            newbody.append(obj)
        return VerilogProcess(newbody, node.sensitivity_list)
    
class ReplaceParameterCalls(TracedTransformer):
        
    def visit_Call(self, node):
        from py4hw.rtl_generation import getAstName

        attr = getAstName(node.func)
        
        #print('checking call', attr)
        if (attr == 'getParameterValue'):
            import astunparse
            #if isinstance(node.func.value, ast.Attribute):
            paramname = getAstName(node.args[0])
            #print('REPLACING getParameterValue ',  astunparse.unparse(node.args[0]), node.args[0])
            return VerilogParameter(paramname)
        elif (attr == 'getParameter'):
            paramname = getAstName(node.args[0])
            return VerilogParameter(paramname)
            
        else:
            #print('WARNING: unhandled call {}'.format(attr))
            pass
                 
        node = ast.NodeTransformer.generic_visit(self, node)
        
        return node

def isSelfAttribute(node):
    """True only for the exact form `self.<name>`."""
    return (isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == 'self')
    
class ReplaceWireCalls(TracedTransformer):
        
    WIRE_METHODS = ('get', 'put', 'prepare')
    
    def visit_Call(self, node):
        from py4hw.rtl_generation import getAstName

        #print('Replacing Wire Call in', ast.unparse(node))
        attr = getAstName(node.func)
        
        # Wire accesses must be of the form self.<wire name>.<method>(...)
        if attr in self.WIRE_METHODS and isinstance(node.func, ast.Attribute):
            if not isSelfAttribute(node.func.value):
                raise TranspilationException(
                    "Cannot transpile '{}': '{}()' is only supported on a wire "
                    "of the form self.<wire name>, but found '{}'".format(
                        ast.unparse(node), attr, ast.unparse(node.func.value)))
                
        #print('checking call', attr)
        if (attr == 'get'):
            #if isinstance(node.func.value, ast.Attribute):
            wirename = getAstName(node.func.value)
            #print('REPLACING GET ', wirename)
            return VerilogWire(wirename)
        
        elif (attr == 'prepare'):
            #print('REPLACE WIRE PUTS FUNC:', attr , node.func.value.attr, node.args)
            left = VerilogWire(node.func.value.attr)
            node = VerilogSynchronousAssignment(left, node.args[0])
        
        elif (attr == 'put'):
            #print('REPLACE WIRE PUTS FUNC:', attr , node.func.value.attr, node.args)
            left = VerilogWire(node.func.value.attr)
            right = ast.NodeTransformer.generic_visit(self, node.args[0])
            node = VerilogAsynchronousAssignment(left, right)
        else:
            print('WARNING: unhandled call {}'.format(attr))
                 
        node = ast.NodeTransformer.generic_visit(self, node)
        
        return node
    
    

class ReplaceOperators(TracedTransformer):
    
    def visit_BinOp(self, node):
        #print('replacing BinOp')
        left = ast.NodeTransformer.generic_visit(self, node.left)
        right = ast.NodeTransformer.generic_visit(self, node.right)
        node =  VerilogOperator(left, node.op, right)
        #node = ast.NodeTransformer.generic_visit(self, node)
        return node

    def logarithmicIteration(op, in_list):
        out_list = []

        for i in range(0, len(in_list), 2):
            if (i < (len(in_list)-1)):
                out_list.append( VerilogOperator(in_list[i], op, in_list[i+1]))
            else:
                out_list.append(in_list[i])
                
        return out_list
        
    def visit_BoolOp(self, node):
        if (len(node.values) == 2):
            left = ast.NodeTransformer.generic_visit(self, node.values[0])
            right = ast.NodeTransformer.generic_visit(self, node.values[1])
            node = VerilogOperator(left, node.op, right)
            return node
        else:
            # create a hierarchy
            in_list = node.values
            
            while (len(in_list) > 1):
                in_list = ReplaceOperators.logarithmicIteration(node.op, in_list)
                
            return in_list[0]
            
                        
                
    
    def visit_Compare(self, node):
        # print('visiting compare')
        left = ast.NodeTransformer.generic_visit(self, node.left)
        right = node.comparators # ast.NodeTransformer.generic_visit(self, node.comparators)
        node = VerilogOperator(left, node.ops, right)            
        return node
    
    def visit_UnaryOp(self, node):
        operand = ast.NodeTransformer.generic_visit(self, node.operand)
        node = VerilogOperator(None, node.op, operand)
        return node

    
class ReplaceExpr(TracedTransformer):
    def visit_Expr(self, node):
        
        return node.value

class ReplaceIfExp(TracedTransformer):
    def visit_IfExp(self, node):
        cond = ast.NodeTransformer.generic_visit(self, node.test)
        positive = ast.NodeTransformer.generic_visit(self, node.body)
        negative = ast.NodeTransformer.generic_visit(self, node.orelse)
        return VerilogTernaryConditionalOperator(cond, positive, negative)
        



class ResolveDictionaryPorts(TracedTransformer):
    """
    Resolves wires stored in dictionaries:

        self.control['mem_read'].prepare(v)   ->   self.mem_read.prepare(v)
        self.status['q_IR'].get()             ->   self.q_IR.get()

    A subscript is rewritten when
      * its base is self.<attr> and the runtime value of <attr> is a dict,
      * the key is a constant string, and
      * the object has a port with that name (created by addIn/addOut).
    The attribute name is then equal to the port name, which is what
    ReplaceWireCalls expects.
    """
    def __init__(self, obj):
        super().__init__()
        self.obj = obj
        self.portNames = set(obj.inPorts.keys()) | \
                         set(obj.outPorts.keys()) | \
                         set(obj.inOutPorts.keys())

    def visit_Subscript(self, node):
        node = self.generic_visit(node)

        if not isSelfAttribute(node.value):
            return node
        container = getattr(self.obj, node.value.attr, None)
        if not isinstance(container, dict):
            return node

        key_node = node.slice
        if not (isinstance(key_node, ast.Constant) and isinstance(key_node.value, str)):
            raise TranspilationException(
                f'Cannot transpile "{ast.unparse(node)}": the key of a wire '
                f'dictionary must be a constant string')

        key = key_node.value
        if key not in container:
            raise TranspilationException(
                f'"{key}" is not a key of self.{node.value.attr}')
        if key not in self.portNames:
            raise TranspilationException(
                f'self.{node.value.attr}["{key}"] is not a port of '
                f'{self.obj.getFullPath()}: create it with addIn/addOut '
                f'using the key as the port name')

        new = ast.Attribute(value=ast.Name(id='self', ctx=ast.Load()),
                            attr=key, ctx=node.ctx)
        return ast.copy_location(new, node)
    
class ReplaceConstant(TracedTransformer):
    def __init__(self):
        super().__init__()

    def visit_Constant(self, node):
        if isinstance(node.value, bool):
            #raise TranspilationException("Boolean constants not supported! Use integers.")
            return VerilogConstant(int(node.value))
        
        return VerilogConstant(node.value)
    
    def visit_Num(self, node):
        return VerilogConstant(node.n)
    
    
class ReplaceAssign(TracedTransformer):
            
    def visit_Assign(self, node):
        if (len(node.targets) > 1):
            raise Exception('{} targets! only 1 is supported'.format(len(node.targets)))
            
        left = ast.NodeTransformer.generic_visit(self, node.targets[0])
        right = ast.NodeTransformer.generic_visit(self, node.value)
            
        if (isinstance(left, VerilogVariable)):
            node = VerilogVariableAssignment(left, right)
        else:
            node =  VerilogSynchronousAssignment(left, right)
        
        return node
    
    def visit_AugAssign(self, node):
        left = node.target
        right = node.value
        
        newvalue = VerilogOperator(left, node.op, right)
        if (isinstance(left, VerilogVariable)):
            node = VerilogVariableAssignment(left, newvalue)
        else:
            node = VerilogSynchronousAssignment(left, newvalue)
        
        return node



class FlattenOperators(TracedTransformer):
    # If recursive operators are found they are extracted, new wires
    # are created and the structure is flattened
    ic = -1

    def loop_visit(self, node):
        self.anyChange = True
        
        while (self.anyChange):
            self.anyChange = False
            node = self.visit(node)
            
        return node
            
    def visit_VerilogBody(self, node):
        self.top = node
        return ast.NodeTransformer.generic_visit(self, node)
    
    def newName(self):
        self.ic += 1
        return 'i{}'.format(self.ic)
    
    def visit_VerilogAsynchronousAssignment(self, node):
        self.sync = False
        return ast.NodeTransformer.generic_visit(self, node)

    def visit_VerilogSynchronousAssignment(self, node):
        self.sync = True
        return ast.NodeTransformer.generic_visit(self, node)
        
    def visit_VerilogOperator(self, node):
        if (isinstance(node.left, VerilogOperator)):
            #print('we should extract left operator')
            wn = self.newName()
            vwd = VerilogWireDeclaration(wn)
            vw = VerilogWire(wn)
            self.top.wires.wires.append(vwd)
            
            if (self.sync):
                assign = VerilogSynchronousAssignment(vw, node.left)
            else:
                assign = VerilogAsynchronousAssignment(vw, node.left)
                
            self.top.process.body.append(assign)
            node.left = vw
            self.anyChange = True 
            
        if (isinstance(node.right, VerilogOperator)):
            #print('we should extract right operator')
            wn = self.newName()
            vwd = VerilogWireDeclaration(wn)
            vw = VerilogWire(wn)
            self.top.wires.wires.append(vwd)
            
            if (self.sync):
                assign = VerilogSynchronousAssignment(vw, node.right)
            else:
                assign = VerilogAsynchronousAssignment(vw, node.right)
                
            self.top.process.body.append(assign)
            node.right = vw
            self.anyChange = True
            
        return node


class VerilogVariableAssignment(ast.AST):
    def __init__(self, left, right):
        self.left = left
        self.right = right
        self._fields = tuple(['left', 'right'])

    def toVerilog(self):
        str = ''
        
        str += Python2VerilogTranspiler.toVerilog(self.left) + '='
        str += Python2VerilogTranspiler.toVerilog(self.right) + ';\n'
        return str
        
class VerilogAsynchronousAssignment(ast.AST):
    def __init__(self, left, right):
        self.left = left
        self.right = right
        self._fields = tuple(['left', 'right'])

    def toVerilog(self):
        str = ''
        
        str += Python2VerilogTranspiler.toVerilog(self.left) + '<='
        str += Python2VerilogTranspiler.toVerilog(self.right) + ';\n'
        return str
        
class VerilogSynchronousAssignment(ast.AST):
    def __init__(self, left, right):
        self.left = left
        self.right = right
        self._fields = tuple(['left', 'right'])

    def toVerilog(self):
        str = ''
        
        str += Python2VerilogTranspiler.toVerilog(self.left) + '<='
        str += Python2VerilogTranspiler.toVerilog(self.right) + ';\n'
        return str

class VerilogOperator(ast.AST):
    def __init__(self, left, op, right):
        if (isinstance(op, list)):
            # we only support single operators
            assert(len(op) == 1)
            op = op[0]
            
        self.left = left
        self.op = self.getOp(op)
        self.right = right
        self._fields = tuple(['left', 'op', 'right'])

    def getOp(self, operator):
        # translated an AST operator into verilog syntax
        # ARITHMETIC
        if (isinstance(operator, ast.Add)):
            return '+'
        elif (isinstance(operator, ast.Sub)):
            return '-'
        elif (isinstance(operator, ast.USub)):
            return '-'
        elif (isinstance(operator, ast.Mult)):
            return '*'
        elif (isinstance(operator, ast.FloorDiv)):
            return '/'
        # BITWISE
        elif (isinstance(operator, ast.Invert)):
            return '~'
        elif (isinstance(operator, ast.BitAnd)):
            return '&'
        elif (isinstance(operator, ast.BitOr)):
            return '|'
        elif (isinstance(operator, ast.BitXor)):
            return '^'
        elif (isinstance(operator, ast.LShift)):
            return '<<'
        elif (isinstance(operator, ast.RShift)):
            return '>>'
        elif (isinstance(operator, ast.Not)):
            return '!'
        # RELATIONAL
        elif (isinstance(operator, ast.And)):
            return '&&'
        elif (isinstance(operator, ast.Or)):
            return '||'
        elif (isinstance(operator, ast.Eq)):
            return '=='
        elif (isinstance(operator, ast.NotEq)):
            return '!='
        elif (isinstance(operator, ast.Lt)):
            return '<'        
        elif (isinstance(operator, ast.LtE)):
            return '<='
        elif (isinstance(operator, ast.Gt)):
            return '>'
        elif (isinstance(operator, ast.GtE)):
            return '>='        
        elif (isinstance(operator, ast.Mod)):
            return '%'
        else:
            raise Exception('operator {} not supported'.format(type(operator)))
            
    def toVerilog(self):
        str = ''
        
        if not(self.left is None):
            # skip for unary operators
            if (isinstance(self.left, VerilogOperator)):
                str += '(' + Python2VerilogTranspiler.toVerilog(self.left)  + ')'
            else:
                str += Python2VerilogTranspiler.toVerilog(self.left) 
            
        str += self.op

        if (isinstance(self.right, VerilogOperator)):
            str += '(' + Python2VerilogTranspiler.toVerilog(self.right) + ')'
        else:
            str += Python2VerilogTranspiler.toVerilog(self.right)

        return str


class VerilogWire(ast.AST):
    '''
    AST node for Verilog Wires
    '''
    def __init__(self, name:str):
        self.name = name
        self._fields = tuple(['name', 'dummy'])

    def toVerilog(self):
        return self.name
    
class VerilogParameter(ast.AST):
    '''
    AST node for Verilog Wires
    '''
    def __init__(self, name:str):
        self.name = name
        self._fields = tuple(['name', 'dummy'])

    def toVerilog(self):
        return self.name
    

class VerilogVariable(ast.AST):
    '''
    AST node for Verilog Wires
    '''
    def __init__(self, name:str, type:str):
        self.name = name
        self.type = type
        self._fields = tuple(['name', 'type'])

    def toVerilog(self):
        return self.name
    
class VerilogWireDeclaration(ast.AST):
    '''
    AST node for Verilog Wires
    '''
    def __init__(self, name:str):
        self.name = name
        self._fields = tuple(['name', 'dummy'])

    def toVerilog(self):
        return 'reg ' + self.name + ';\n'


class VerilogVariableDeclaration(ast.AST):
    '''
    AST node for Verilog Wires
    '''
    def __init__(self, name:str, vartype:str):
        self.name = name
        self.type = vartype
        self._fields = tuple(['name', 'type'])

    def toVerilog(self):
        return '{} {};\n'.format(self.type, self.name )


class VerilogDeclarations(ast.AST):
    # wire declaration section at the beginning of the module
    def __init__(self):
        self.wires = []
        self.variables = []
        self._fields = tuple(['wires', 'variables'])
        
    def toVerilog(self):
        str = ''
        
        for w in self.wires:
            str += Python2VerilogTranspiler.toVerilog(w)

        for v in self.variables:
            str += Python2VerilogTranspiler.toVerilog(v)
            
        return str    

class VerilogInitial(ast.AST):
    def __init__(self):
        self.body = []
        self._fields = tuple(['body', 'dummy'])
        
    def toVerilog(self):
        str = 'initial\n'
        str += 'begin\n'
        
        for st in self.body:
            str += Python2VerilogTranspiler.toVerilog(st) 

        str += 'end\n'            
        return str            

class VerilogProcess(ast.AST):
    def __init__(self, body, sensitivity):
        assert(isinstance(body, list))
        self.body = body
        self.sensitivity_list = sensitivity
        self._fields = tuple(['body', 'sensitivity_list'])
        
    def toVerilog(self):
        str = 'always @({})\n'.format(self.sensitivity_list)
        str += 'begin\n'
        
        for st in self.body:
            str += Python2VerilogTranspiler.toVerilog(st) 

        str += 'end\n'            
        return str            
    
class VerilogBody(ast.AST):
    '''
    AST node to wrap body
    '''
    def __init__(self, wires, initial, process):
        self.wires = wires
        self.init = initial
        self.process = process
        self._fields = tuple(['wires', 'init','process'])
    
    def toVerilog(self):
        str = ''
        
        str += '// wire/variable declaration \n'
        str += Python2VerilogTranspiler.toVerilog(self.wires)

        str += '// initial \n'
        str += Python2VerilogTranspiler.toVerilog(self.init)

        str += '// process \n'
        str += Python2VerilogTranspiler.toVerilog(self.process)
        return str
            
            
class VerilogIf(ast.AST):
    def __init__(self, condition, positive, negative):
        self.condition = condition
        self.positive = positive
        self.negative = negative
        self._fields = tuple(['condition', 'positive', 'negative'])
        
    def toVerilog(self):
        str = 'if (' + Python2VerilogTranspiler.toVerilog(self.condition) + ')\n'
        str += 'begin\n'
        str += Python2VerilogTranspiler.toVerilog(self.positive) + '\n'
        str += 'end\n'
        
        if (len(self.negative) > 0):
            str += 'else\n'
            str += 'begin\n'
            str += Python2VerilogTranspiler.toVerilog(self.negative) + '\n'
            str += 'end\n'
        return str
    
class VerilogComment(ast.AST):
    def __init__(self, value):
        self.value = value
        self._fields = tuple(['value', 'dummy'])
    
    def toVerilog(self):
        return '/* {} */\n'.format(self.value)
    
class VerilogConstant(ast.AST):
    def __init__(self, value):
        self.value = value
        self._fields = tuple(['condition', 'positive', 'negative'])
        
    def toVerilog(self):
        return '{}'.format(self.value)
    
class VerilogTernaryConditionalOperator(ast.AST):
    def __init__(self, cond, positive, negative):
        self.condition = cond
        self.positive = positive
        self.negative = negative
        self._fields = tuple(['condition', 'positive', 'negative'])

    def toVerilog(self):
        return '({}) ? {} : {}'.format(Python2VerilogTranspiler.toVerilog(self.condition),
            Python2VerilogTranspiler.toVerilog(self.positive),
            Python2VerilogTranspiler.toVerilog(self.negative))

class VerilogCaseItem(ast.AST):
    

    def __init__(self, value, body):
        self.value = value          # AST node
        self.body = body or []  
        self._fields = ("value", "body")
        
class VerilogCase(ast.AST):
    
    def __init__(self, var, cases, default):
        self.var = var
        self.cases = cases # list of VerilogCaseItems
        self.default = default or []
        self._fields = tuple(['var', 'cases', 'default'])
        
    def toVerilog(self):
        str = 'case ({})\n'.format(Python2VerilogTranspiler.toVerilog(self.var))
        for item in self.cases:
            case = Python2VerilogTranspiler.toVerilog(item.value)
            sts = item.body
            
            str += f'{case}: '
            
            if len(sts) > 1:
                str += 'begin\n'

            for st in sts:
                str += '{}\n'.format(Python2VerilogTranspiler.toVerilog(st))

            if len(sts) > 1:
                str += 'end\n'
                
        str += 'default:'
        sts = self.default
        if len(sts) > 1:
            str += 'begin\n'

        for st in sts:
            str += '{}\n'.format(Python2VerilogTranspiler.toVerilog(st))

        if len(sts) > 1:
            str += 'end\n'

        str += 'endcase\n'            
        
        return str
    
class IfTreeToCaseTransformer(ast.NodeTransformer):

    def visit_If(self, node):
        match = self.try_match_if_chain(node)
        if match:
            return match
        else:
            # No match, visit children normally
            return self.generic_visit(node)

    def try_match_if_chain(self, node):
        """Check if an If/elif/else chain is all 'var == value' tests on the same var."""
        var_expr = None
        cases = [] # it must be a list
        default_body = None

        cur = node
        while True:
            if not isinstance(cur.test, ast.Compare):
                return None
            cmp = cur.test

            # Must be: single op ==, one comparator
            if len(cmp.ops) != 1 or not isinstance(cmp.ops[0], ast.Eq):
                return None
            if len(cmp.comparators) != 1:
                return None

            lhs = cmp.left
            rhs = cmp.comparators[0]

            # Allow Name or Attribute for the var
            if not isinstance(lhs, (ast.Name, ast.Attribute)):
                return None

            if var_expr is None:
                var_expr = lhs
            elif not self.same_var(var_expr, lhs):
                return None

            cases.append(VerilogCaseItem(rhs, cur.body))

            # Follow to elif
            if len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If):
                cur = cur.orelse[0]
            else:
                if cur.orelse:
                    default_body = cur.orelse
                break

        # Only convert if we have at least 2 cases
        if len(cases) >= 2:
            return VerilogCase(
                var=var_expr,
                cases=cases,
                default=default_body
            )

        return None

    def same_var(self, a, b):
        """Check if two Name/Attribute ASTs refer to the same variable textually."""
        return ast.dump(a) == ast.dump(b)
