Name:           python-fluent-syntax
Version:        0.19.0
Release:        1%{?dist}
Summary:        Parser for Mozilla Fluent translations
License:        Apache-2.0
URL:            https://github.com/projectfluent/python-fluent
Source0:        https://files.pythonhosted.org/packages/51/52/de75f2faf499ed5a089acff2ab8bda5fc3b8db8a3f1615428ef9ccbf1917/fluent.syntax-0.19.0.tar.gz
BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  python3-setuptools
BuildRequires:  pyproject-rpm-macros

%description
Python tools for parsing and serializing Fluent translation catalogs.

%package -n python3-fluent-syntax
Summary:        Parser for Mozilla Fluent translations in Python 3

%description -n python3-fluent-syntax
Python tools for parsing and serializing Fluent translation catalogs.

%prep
%autosetup -n fluent.syntax-%{version}

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files fluent

%files -n python3-fluent-syntax -f %{pyproject_files}
%doc README.rst

%changelog
* Thu Dec 17 2026 Daniel Nylander <daniel@danielnylander.se> - 0.19.0-1
- Provide the Fluent parser needed by svlang.
