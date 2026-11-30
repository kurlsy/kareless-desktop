"""Deterministic technical notice/source evidence, not a legal certificate.

Read only installed metadata and explicitly reviewed LOCAL provenance. No network,
package installation, source execution, legal classification or publication.
Development staging can record unresolved inputs; public release checks reject them.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata as metadata
import io
import json
import os
from pathlib import Path, PurePosixPath
import platform as host_platform
import re
import sys
import sysconfig
import tarfile
import zipfile

from packaging.markers import default_environment
from packaging.requirements import Requirement, InvalidRequirement
from packaging.utils import canonicalize_name
try:
    from packaging.licenses import canonicalize_license_expression, InvalidLicenseExpression
except ImportError:
    canonicalize_license_expression = None
    InvalidLicenseExpression = ValueError

from scripts.release_safety import assert_release_safe, bad_name, scan_bytes
from scripts.release_version import ROOT, checked_version

PLATFORMS = frozenset(('windows-x64','macos-x64','macos-arm64'))
PACKAGE_ROOTS = ('pymobiledevice3','keyring','cryptography','pillow','pywebview','pyinstaller')
GO_VERSION = 'go1.27.4'
MAX_FILE = 200_000_000
MAX_NOTICE = 1_000_000
MAX_REPORT = 2_000_000
HEX = re.compile(r'^[a-f0-9]{64}$')
IDENT = re.compile(r'^[a-z0-9][a-z0-9.-]{0,119}$')
OPAQUE_SUFFIXES = frozenset(('.exe','.dll','.pyd','.so','.dylib'))


class ComplianceError(ValueError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True)+'\n').encode('utf-8')


def safe_relative(name):
    if (not isinstance(name,str) or not name or len(name)>350 or '\\' in name or
            any(ord(c)<32 or ord(c)==127 for c in name) or name.startswith('/') or
            any(part in ('','.','..') for part in name.split('/')) or ':' in name):
        raise ComplianceError('Unsafe evidence path')
    return name


def file_bytes(path, limit=MAX_FILE):
    path=Path(path)
    if path.is_symlink() or not path.is_file() or not 0<path.stat().st_size<=limit:
        raise ComplianceError('Missing, linked, empty or oversized evidence input')
    return path.read_bytes()


def rooted_file(root, name, limit=MAX_FILE):
    name=safe_relative(name)
    root=Path(root).resolve()
    path=root/name
    if (any((root/Path(*PurePosixPath(name).parts[:i])).is_symlink()
            for i in range(1,len(PurePosixPath(name).parts)+1)) or
            not path.resolve().is_relative_to(root)):
        raise ComplianceError('Linked or escaping evidence input')
    return file_bytes(path,limit)


def notice_bytes(path):
    data=file_bytes(path,MAX_NOTICE)
    if scan_bytes(data,'notice input'):
        raise ComplianceError('Credential-like material cannot be staged as a notice')
    return data


def customer_paths(root):
    raw=rooted_file(root,'scripts/customer-source-manifest.txt',MAX_NOTICE).decode('utf-8')
    paths=[]
    for row in raw.splitlines():
        name=row.strip()
        if not name or name.startswith('#'):continue
        safe_relative(name)
        if (name in paths or name.startswith('cloud/') or name.startswith('.') or
                bad_name(name) or any(part in ('build','dist','.git','.venv','__pycache__') for part in PurePosixPath(name).parts)):
            raise ComplianceError('Customer source scope contains an unapproved path')
        rooted_file(root,name)
        paths.append(name)
    if not {'LICENSE','THIRD_PARTY_NOTICES.md'}<=set(paths):
        raise ComplianceError('Customer source scope lacks project license/notices')
    assert_release_safe(Path(root),paths)
    return sorted(paths)


def source_zip(root):
    paths=customer_paths(root)
    out=io.BytesIO();records=[]
    with zipfile.ZipFile(out,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
        for name in paths:
            data=rooted_file(root,name)
            info=zipfile.ZipInfo(name,date_time=(1980,1,1,0,0,0))
            info.create_system=3
            info.compress_type=zipfile.ZIP_DEFLATED
            info.external_attr=(0o755 if name.endswith(('.command','.sh')) else 0o644)<<16
            archive.writestr(info,data)
            records.append({'path':name,'sha256':digest(data),'size':len(data)})
    return out.getvalue(),records


def target_environment(tag):
    if tag not in PLATFORMS:raise ComplianceError('Unsupported compliance target')
    env=default_environment()
    env.update(sys_platform='win32' if tag=='windows-x64' else 'darwin',
               os_name='nt' if tag=='windows-x64' else 'posix',
               platform_system='Windows' if tag=='windows-x64' else 'Darwin',
               platform_machine='arm64' if tag=='macos-arm64' else 'AMD64' if tag=='windows-x64' else 'x86_64')
    matches=(sys.platform==env['sys_platform'] and
             host_platform.machine().lower() in ({'amd64','x86_64'} if tag=='windows-x64' else {env['platform_machine']}))
    return env,matches


def license_expression(value):
    if not isinstance(value,str) or not value.strip() or len(value)>500 or canonicalize_license_expression is None:return None
    try:return canonicalize_license_expression(value.strip())
    except InvalidLicenseExpression:return None


def installed_notice_files(dist):
    name=canonicalize_name(dist.metadata.get('Name',''))
    listed=[]
    # A wheel can ship vendored distributions with their own dist-info and
    # license files. Only the owning wheel's top-level metadata is in scope.
    for item in dist.files or []:
        if not item.parts:continue
        if any(part.casefold().endswith('.dist-info') for part in item.parts):
            safe_relative(str(item))
        root=item.parts[0]
        if not root.casefold().endswith('.dist-info'):continue
        package, separator, version=root[:-len('.dist-info')].rpartition('-')
        if separator and canonicalize_name(package)==name and version==dist.version:
            listed.append(item)
    declared=dist.metadata.get_all('License-File') or []
    chosen={}
    for entry in declared:
        safe_relative(entry)
        relative=PurePosixPath(entry)
        candidates=[p for p in listed if p.parts[1:] in (relative.parts,('licenses',*relative.parts))]
        if len(candidates)!=1:raise ComplianceError('Declared license file missing or ambiguous')
        chosen[str(candidates[0])]=candidates[0]
    # Legacy wheels may include notices without License-File headers. Copy the
    # existing text, but never infer its legal identity from its filename.
    for item in listed:
        if '.dist-info/' in str(item) and any(word in item.name.lower() for word in ('license','notice','copying','copyright')):
            chosen[str(item)]=item
    result=[]
    for name,item in sorted(chosen.items()):
        safe_relative(name)
        result.append((name,notice_bytes(dist.locate_file(item))))
    return result


def distribution_inventory(tag, *, distributions=None, environment=None):
    env=environment or target_environment(tag)[0]
    groups={}
    for dist in list(distributions) if distributions is not None else metadata.distributions():
        name=canonicalize_name(dist.metadata.get('Name',''))
        if name:groups.setdefault(name,[]).append(dist)
    selected={};todo=[(name,frozenset()) for name in PACKAGE_ROOTS];processed=set();issues=[];evidence={}
    while todo:
        name,extras=todo.pop();name=canonicalize_name(name)
        state=(name,extras)
        if state in processed:continue
        processed.add(state)
        choices=groups.get(name,[])
        if len(choices)!=1:
            issues.append(('missing-distribution:' if not choices else 'duplicate-distribution:')+name)
            continue
        dist=choices[0]
        if name not in selected:
            expression=license_expression(dist.metadata.get('License-Expression')) or license_expression(dist.metadata.get('License'))
            item={'name':name,'version':dist.version,'licenseExpression':expression,
                  'licenseClassifiers':[x for x in dist.metadata.get_all('Classifier') or [] if x.startswith('License ::')],
                  'notices':[],'dependencies':[],'source':None}
            if not IDENT.fullmatch(name) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.+!-]{0,119}',dist.version):
                raise ComplianceError('Unsafe distribution identity')
            if expression is None:issues.append('unresolved-license:'+name)
            try:notices=installed_notice_files(dist)
            except ComplianceError:
                notices=[];issues.append('missing-declared-notice:'+name)
            for index,(original,data) in enumerate(notices):
                rel='licenses/python/'+name+'/'+str(index)+'-'+PurePosixPath(original).name
                safe_relative(rel)
                evidence[rel]=data
                item['notices'].append({'path':rel,'sha256':digest(data),'size':len(data)})
            if not notices:issues.append('missing-notice:'+name)
            selected[name]=item
        for raw in dist.requires or []:
            try:req=Requirement(raw)
            except InvalidRequirement:
                issues.append('invalid-requirement:'+name);continue
            if req.marker and not any(req.marker.evaluate({**env,'extra':extra}) for extra in {''}|set(extras)):continue
            dependency=canonicalize_name(req.name)
            if dependency not in selected[name]['dependencies']:selected[name]['dependencies'].append(dependency)
            choices=groups.get(dependency,[])
            if len(choices)==1 and not req.specifier.contains(choices[0].version,prereleases=True):
                issues.append('dependency-version:'+dependency)
            if req.url:issues.append('unreviewed-direct-requirement:'+dependency)
            todo.append((dependency,frozenset(req.extras)))
    for item in selected.values():item['dependencies'].sort()
    return sorted(selected.values(),key=lambda d:d['name']),evidence,sorted(set(issues))


def local_provenance(path):
    if path is None:return {'schema':1,'sources':[],'nativeComponents':[],'nativeFiles':[],'pythonLicenses':[]}
    value=json.loads(file_bytes(path,MAX_REPORT))
    if not isinstance(value,dict) or value.get('schema')!=1:raise ComplianceError('Invalid local provenance')
    for field in ('sources','nativeComponents','nativeFiles','pythonLicenses'):
        if not isinstance(value.get(field,[]),list):raise ComplianceError('Invalid local provenance list')
    return value


def reviewed_python_notices(packages, provenance, evidence, issues):
    selected={item['name']:item for item in packages};seen=set()
    for choice in provenance.get('pythonLicenses',[]):
        if not isinstance(choice,dict):raise ComplianceError('Invalid reviewed Python notice input')
        name=choice.get('name');item=selected.get(name)
        if (not item or name in seen or choice.get('version')!=item['version'] or
                choice.get('reviewed') is not True or
                choice.get('installedNoticeHashes')!=sorted(n['sha256'] for n in item['notices'])):
            raise ComplianceError('Python notice review is not bound to the selected installed input')
        seen.add(name);expression=license_expression(choice.get('licenseExpression'))
        if not expression or item['licenseExpression'] not in (None,expression):
            raise ComplianceError('Reviewed identity is missing or conflicts with declared license')
        for index,notice in enumerate(choice.get('notices',[])):
            data=notice_bytes(notice.get('file',''))
            if digest(data)!=notice.get('sha256'):raise ComplianceError('Reviewed Python notice hash mismatch')
            rel='licenses/python/'+name+'/reviewed-'+str(index)+'.txt';evidence[rel]=data
            item['notices'].append({'path':rel,'sha256':digest(data),'size':len(data)})
        item['licenseExpression']=expression
        item['identityReview']='version-and-notice-hash-bound-local-review'
        if item['notices']:
            issues[:]=[issue for issue in issues if issue not in ('unresolved-license:'+name,'missing-notice:'+name)]


def reviewed_source(item, name, version, evidence):
    if (not isinstance(item,dict) or item.get('name')!=name or item.get('version')!=version or
            item.get('reviewed') is not True or not HEX.fullmatch(str(item.get('sha256','')))):
        raise ComplianceError('Unreviewed or mismatched local source input')
    from urllib.parse import urlsplit
    origin=item.get('origin','')
    parts=urlsplit(origin)
    if parts.scheme!='https' or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ComplianceError('Source origin must be a credential-free HTTPS reference')
    path=Path(item.get('file',''))
    data=file_bytes(path)
    if digest(data)!=item['sha256']:raise ComplianceError('Reviewed source hash mismatch')
    suffix=''.join(path.suffixes[-2:]) if path.name.endswith(('.tar.gz','.tar.xz','.tar.bz2')) else path.suffix
    if suffix not in ('.zip','.tar.gz','.tar.xz','.tar.bz2'):raise ComplianceError('Source input must be a reviewed source archive')
    # Inspect names without extracting or executing upstream content.
    if suffix=='.zip':
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names=[x.filename.rstrip('/') for x in archive.infolist()]
            if len(names)>50000:raise ComplianceError('Oversized source archive inventory')
            for member in archive.infolist():
                if ((member.external_attr>>16)&0o170000)==0o120000:raise ComplianceError('Linked upstream archive input needs separate review')
    else:
        with tarfile.open(fileobj=io.BytesIO(data),mode='r:*') as archive:
            members=archive.getmembers();names=[x.name.rstrip('/') for x in members]
            if len(members)>50000 or any(not(x.isfile() or x.isdir()) for x in members):
                raise ComplianceError('Special upstream archive input needs separate review')
    if len(names)!=len(set(names)):raise ComplianceError('Duplicate upstream source archive member')
    for member in names:safe_relative(member)
    rel='source/upstream/'+name+'-'+version+suffix
    safe_relative(rel);evidence[rel]=data
    return {'path':rel,'sha256':digest(data),'size':len(data),'origin':origin,'reviewed':True}


def native_files(app):
    found=[]
    for file in sorted(Path(app).rglob('*')):
        if file.is_symlink():continue  # macOS framework aliases are checked by the updater ZIP validator.
        if not file.is_file() or 'legal' in file.relative_to(app).parts:continue
        with file.open('rb') as stream:magic=stream.read(4)
        if file.name in ('Kareless','KarelessUpdater','KarelessDeviceCLI') or file.suffix.lower() in OPAQUE_SUFFIXES or magic[:2]==b'MZ' or magic in (b'\xcf\xfa\xed\xfe',b'\xce\xfa\xed\xfe',b'\xca\xfe\xba\xbe',b'\xfe\xed\xfa\xcf',b'\xfe\xed\xfa\xce',b'\xbe\xba\xfe\xca',b'\xca\xfe\xba\xbf',b'\xbf\xba\xfe\xca'):
            found.append(file.relative_to(app).as_posix())
    return sorted(found)


def legal_root(app,tag):
    if tag not in PLATFORMS:raise ComplianceError('Unsupported compliance target')
    return Path(app)/('legal' if tag=='windows-x64' else 'Contents/Resources/legal')


def stage(app, tag, *, root=ROOT, provenance_path=None, go_root=None, distributions=None, environment=None,
          python_license=None):
    root=Path(root);app=Path(app)
    if app.is_symlink() or not app.is_dir():raise ComplianceError('Built application missing or linked')
    version=checked_version(root,scope='desktop')
    env,host_match=target_environment(tag)
    if environment is not None:env=environment
    packages,evidence,issues=distribution_inventory(tag,distributions=distributions,environment=env)
    if not host_match:issues.append('target-host-mismatch')
    provenance=local_provenance(provenance_path)
    reviewed_python_notices(packages,provenance,evidence,issues)
    sources={}
    for entry in provenance.get('sources',[]):
        key=(entry.get('name'),entry.get('version'))
        if key in sources:raise ComplianceError('Duplicate reviewed source input')
        sources[key]=entry
    for package in packages:
        key=(package['name'],package['version'])
        if key in sources:package['source']=reviewed_source(sources[key],*key,evidence)
        else:issues.append('missing-source:'+package['name'])
    for name in ('LICENSE','THIRD_PARTY_NOTICES.md'):
        evidence[name]=rooted_file(root,name,MAX_NOTICE)
    source,source_files=source_zip(root)
    evidence['source/Kareless-desktop-source.zip']=source
    toolchains=[]
    default_python_notice=Path(sysconfig.get_path('stdlib'))/'LICENSE.txt'
    if not default_python_notice.is_file():
        default_python_notice=Path(sys.base_prefix)/'LICENSE.txt'
    python_version=host_platform.python_version()
    for name,tool_version,path in (
        ('python-runtime',python_version,Path(python_license) if python_license else default_python_notice),
        ('go-runtime',GO_VERSION,Path(go_root)/'LICENSE' if go_root else None),
    ):
        item={'name':name,'version':tool_version,'notices':[],'source':None}
        try:
            if path is None:raise ComplianceError('Toolchain notice missing')
            data=notice_bytes(path);rel='licenses/toolchains/'+name+'/LICENSE.txt';evidence[rel]=data
            item['notices']=[{'path':rel,'sha256':digest(data),'size':len(data)}]
            if name=='go-runtime' and file_bytes(Path(go_root)/'VERSION',MAX_NOTICE).splitlines()[0].decode()!=GO_VERSION:
                issues.append('go-toolchain-version')
        except ComplianceError:issues.append('missing-notice:'+name)
        key=(name,tool_version)
        if key in sources:item['source']=reviewed_source(sources[key],*key,evidence)
        else:issues.append('missing-source:'+name)
        toolchains.append(item)
    native_components=[];native_ids={'kareless','python-runtime','go-runtime',*(p['name'] for p in packages)}
    for item in provenance.get('nativeComponents',[]):
        if not isinstance(item,dict) or item.get('reviewed') is not True:raise ComplianceError('Unreviewed native component')
        name=item.get('name','');v=item.get('version','')
        if not IDENT.fullmatch(name) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.+!-]{0,119}',v):raise ComplianceError('Unsafe native component identity')
        if name in native_ids:raise ComplianceError('Duplicate or ambiguous native component identity')
        native_ids.add(name)
        entry={'name':name,'version':v,'licenseExpression':license_expression(item.get('licenseExpression')),'notices':[],'source':None}
        if not entry['licenseExpression']:issues.append('unresolved-license:'+name)
        for index,notice in enumerate(item.get('notices',[])):
            data=notice_bytes(notice.get('file',''))
            if digest(data)!=notice.get('sha256'):raise ComplianceError('Native notice hash mismatch')
            rel='licenses/native/'+name+'/'+str(index)+'.txt';evidence[rel]=data
            entry['notices'].append({'path':rel,'sha256':digest(data),'size':len(data)})
        if not entry['notices']:issues.append('missing-notice:'+name)
        key=(name,v)
        if key in sources:entry['source']=reviewed_source(sources[key],*key,evidence)
        else:issues.append('missing-source:'+name)
        native_components.append(entry)
    opaque=native_files(app);mapping=[];mapped=set()
    known={'kareless',*(p['name'] for p in packages),*(p['name'] for p in toolchains),*(p['name'] for p in native_components)}
    for entry in provenance.get('nativeFiles',[]):
        path=safe_relative(entry.get('path',''));components=entry.get('components',[])
        if (entry.get('reviewed') is not True or path in mapped or not isinstance(components,list) or
                not components or any(not isinstance(x,str) or x not in known for x in components)):
            raise ComplianceError('Invalid native input attribution')
        mapped.add(path);mapping.append({'path':path,'components':sorted(set(components)),'reviewed':True})
    if mapped!=set(opaque):issues.append('native-input-attribution-incomplete')
    report={'schema':1,'product':'Kareless','version':version,'platform':tag,
            'scope':'declared-build-inputs','requiredRoots':list(PACKAGE_ROOTS),'environment':env,
            'targetHostMatched':host_match,'packages':packages,'toolchains':toolchains,
            'nativeComponents':sorted(native_components,key=lambda x:x['name']),
            'nativeFiles':sorted(mapping,key=lambda x:x['path']),'customerSourceFiles':source_files,
            'issues':sorted(set(issues)),'evidence':[]}
    # Unknown identity/closure/native attribution can hide required source inputs.
    # Do not call the delivered sources complete while any input is unresolved.
    report['sourceComplete']=not issues
    report['technicalEvidenceComplete']=not issues
    for path,data in sorted(evidence.items()):
        report['evidence'].append({'path':path,'sha256':digest(data),'size':len(data)})
    destination=legal_root(app,tag)
    if destination.exists():raise ComplianceError('Refusing to overwrite an existing staged evidence directory')
    # All source/provenance reads and validation happen before any output write.
    destination.mkdir(parents=True)
    for path,data in sorted(evidence.items()):
        target=destination/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
    (destination/'compliance.json').write_bytes(json_bytes(report))
    return report


def _verify_archive(archive,tag,version,*,root=ROOT):
    prefix='Kareless/legal/' if tag=='windows-x64' else 'Kareless.app/Contents/Resources/legal/'
    with zipfile.ZipFile(archive) as bundle:
        try:info=bundle.getinfo(prefix+'compliance.json')
        except KeyError:raise ComplianceError('Public release lacks technical notice/source evidence') from None
        if not 0<info.file_size<=MAX_REPORT:raise ComplianceError('Oversized evidence report')
        report=json.loads(bundle.read(info))
        if not isinstance(report,dict):raise ComplianceError('Invalid evidence report')
        if (report.get('schema')!=1 or report.get('product')!='Kareless' or report.get('version')!=version or
                report.get('platform')!=tag or report.get('scope')!='declared-build-inputs' or
                report.get('requiredRoots')!=list(PACKAGE_ROOTS) or report.get('targetHostMatched') is not True or
                report.get('issues')!=[] or report.get('sourceComplete') is not True or
                report.get('technicalEvidenceComplete') is not True):
            raise ComplianceError('Public release evidence is incomplete or unreviewed')
        packages=report.get('packages',[]);tools=report.get('toolchains',[]);native=report.get('nativeComponents',[])
        if any(not isinstance(group,list) or not all(isinstance(item,dict) for item in group) for group in (packages,tools,native)):
            raise ComplianceError('Invalid evidence component list')
        names=[p.get('name') for p in packages]
        if len(names)!=len(set(names)) or not set(PACKAGE_ROOTS)<=set(names):raise ComplianceError('Missing or duplicate required package evidence')
        available={};expected=set();total=0
        for entry in report.get('evidence',[]):
            path=safe_relative(entry.get('path',''))
            if path in expected or not HEX.fullmatch(str(entry.get('sha256',''))):raise ComplianceError('Invalid evidence index')
            expected.add(path)
            member=bundle.getinfo(prefix+path)
            if member.file_size!=entry.get('size') or not 0<member.file_size<=MAX_FILE:raise ComplianceError('Evidence size mismatch')
            total+=member.file_size
            if total>800_000_000:raise ComplianceError('Evidence set exceeds its bounded size')
            data=bundle.read(member)
            if digest(data)!=entry['sha256']:raise ComplianceError('Evidence hash mismatch')
            available[path]=data
        actual={x.filename[len(prefix):] for x in bundle.infolist() if x.filename.startswith(prefix) and not x.is_dir()}
        if actual!=expected|{'compliance.json'}:raise ComplianceError('Evidence directory and index disagree')
        for path in ('LICENSE','THIRD_PARTY_NOTICES.md'):
            if available.get(path)!=rooted_file(root,path,MAX_NOTICE):raise ComplianceError('Project notice differs from reviewed source')
        for group in (packages,tools,native):
            for item in group:
                if group is not tools and not license_expression(item.get('licenseExpression')):raise ComplianceError('Unknown license identity in release')
                notices=item.get('notices',[]);source=item.get('source')
                if not notices or not isinstance(source,dict) or source.get('reviewed') is not True:
                    raise ComplianceError('Missing license/source input in release')
                for record in [*notices,source]:
                    data=available.get(record.get('path'))
                    if data is None or digest(data)!=record.get('sha256') or len(data)!=record.get('size'):
                        raise ComplianceError('Unindexed license/source record')
        if len(tools)!=2 or {x.get('name') for x in tools}!={'python-runtime','go-runtime'}:raise ComplianceError('Missing toolchain evidence')
        component_names=[x.get('name') for x in [*packages,*tools,*native]]
        if len(component_names)!=len(set(component_names)):raise ComplianceError('Ambiguous release component identity')
        if next(x for x in tools if x['name']=='go-runtime')['version']!=GO_VERSION:raise ComplianceError('Unexpected Go source/toolchain evidence')
        selected=set(names)
        if any(dep not in selected for item in packages for dep in item.get('dependencies',[])):
            raise ComplianceError('Incomplete selected dependency closure')
        project_source=available.get('source/Kareless-desktop-source.zip')
        if project_source is None:raise ComplianceError('Customer source archive missing')
        with zipfile.ZipFile(io.BytesIO(project_source)) as source:
            wanted=customer_paths(root)
            if sorted(source.namelist())!=wanted:raise ComplianceError('Customer source scope differs from reviewed allowlist')
            for path in wanted:
                if source.read(path)!=rooted_file(root,path):raise ComplianceError('Customer source differs from reviewed tree')
        opaque=[]
        app_prefix='Kareless/' if tag=='windows-x64' else 'Kareless.app/'
        for member in bundle.infolist():
            if member.is_dir() or member.filename.startswith(prefix) or ((member.external_attr>>16)&0o170000)==0o120000:continue
            with bundle.open(member) as stream:magic=stream.read(4)
            if PurePosixPath(member.filename).name in ('Kareless','KarelessUpdater','KarelessDeviceCLI') or PurePosixPath(member.filename).suffix.lower() in OPAQUE_SUFFIXES or magic[:2]==b'MZ' or magic in (b'\xcf\xfa\xed\xfe',b'\xce\xfa\xed\xfe',b'\xca\xfe\xba\xbe',b'\xfe\xed\xfa\xcf',b'\xfe\xed\xfa\xce',b'\xbe\xba\xfe\xca',b'\xca\xfe\xba\xbf',b'\xbf\xba\xfe\xca'):
                opaque.append(member.filename[len(app_prefix):])
        mapping=report.get('nativeFiles',[])
        known={'kareless',*(x.get('name') for x in packages),*(x.get('name') for x in tools),*(x.get('name') for x in native)}
        if (len({x.get('path') for x in mapping})!=len(mapping) or
                {x.get('path') for x in mapping}!=set(opaque) or
                any(x.get('reviewed') is not True or not x.get('components') or
                    any(name not in known for name in x['components']) for x in mapping)):
            raise ComplianceError('Native input attribution is incomplete')
        return {'technicalEvidenceVerified':True,'sourceComplete':True,'legalComplianceCertified':False,
                'packages':len(packages),'nativeFiles':len(mapping)}


def verify_archive(archive,tag,version,*,root=ROOT):
    try:
        return _verify_archive(archive,tag,version,root=root)
    except ComplianceError:
        raise
    except (OSError,KeyError,TypeError,AttributeError,ValueError,RuntimeError,zipfile.BadZipFile):
        raise ComplianceError('Malformed or missing technical evidence') from None


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--platform',required=True,choices=sorted(PLATFORMS))
    parser.add_argument('--app',required=True,type=Path)
    parser.add_argument('--provenance',type=Path)
    parser.add_argument('--go-root',type=Path)
    args=parser.parse_args(argv)
    if args.provenance is None and os.getenv('KARELESS_BUILD_PROVENANCE'):
        args.provenance=Path(os.environ['KARELESS_BUILD_PROVENANCE'])
    try:report=stage(args.app,args.platform,provenance_path=args.provenance,go_root=args.go_root)
    except (ComplianceError,OSError,ValueError,RuntimeError,TypeError,AttributeError,zipfile.BadZipFile,tarfile.TarError):
        parser.exit(1,'Evidence staging failed; no complete delivery is claimed.\n')
    print(json.dumps({'version':report['version'],'platform':report['platform'],
        'technicalEvidenceComplete':report['technicalEvidenceComplete'],'sourceComplete':report['sourceComplete'],
        'issues':report['issues'],'legalComplianceCertified':False},sort_keys=True))
    return 0


if __name__=='__main__':raise SystemExit(main())
