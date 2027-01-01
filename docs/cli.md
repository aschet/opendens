# Command Line

The program opendensity provides the functions of the library on the command line. It can also be started with python -m opendensity.

```{eval-rst}
.. argparse::
   :module: opendensity.cli
   :func: _parser
   :prog: opendensity
   :nodefault:
```

## Exit Status

| Status | Meaning |
|---|---|
| 0 | Success |
| 1 | Expected failure or declined confirmation |
| 2 | Invalid usage |
| 130 | Interrupted with Ctrl+C |
| 143 | Terminated with SIGTERM |
